"""Namespace user write paths: role changes, removals and the roles:w lockout guards."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.SSOConnection import SSOConnection
from tenant.routes.v1 import users_mutations

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"


@pytest.fixture(autouse=True)
def no_advisory_lock(monkeypatch):
    # Cloud removals and role changes take the per-namespace lock on the root DB.
    monkeypatch.setattr(
        "tenant.services.namespace_user_service.community_admin_lock",
        lambda namespace=None: nullcontext(),
    )


@pytest.fixture
def remove_user(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(Namespace, "remove_user", mock)
    return mock


@pytest.fixture
def client(route_client, tenant_db, remove_user):
    admin = Role(name="admin", endpoints={"roles": "rw"})
    viewer = Role(name="viewer", endpoints={})
    tenant_db.add_all(
        [
            admin,
            viewer,
            NamespaceUser(name="bob", roles=[admin]),  # the caller
            NamespaceUser(name="alice", roles=[viewer]),
        ]
    )
    tenant_db.flush()
    # A plain stand-in for the caller's role: an ORM Role here would be swept
    # into the session that some tests roll back.
    return route_client(users_mutations, roles=[SimpleNamespace(endpoints={"roles": "rw"})])


def _user(tenant_db, name):
    tenant_db.expire_all()
    return tenant_db.query(NamespaceUser).filter_by(name=name).first()


@pytest.mark.cloud_only
def test_update_roles(client, tenant_db):
    resp = client.post(f"/api/v1/users/alice{NS}", data={"roles": "admin"})

    assert resp.status_code == 200, resp.text
    assert [r.name for r in _user(tenant_db, "alice").roles] == ["admin"]


@pytest.mark.cloud_only
def test_cannot_assign_a_role_that_grants_more_than_the_caller_has(
    route_client, tenant_db, remove_user
):
    # carol manages users but holds nothing else: she can't hand out "admin".
    manager = Role(name="manager", endpoints={"namespace_users": "rw"})
    admin = Role(name="admin", endpoints={"roles": "rw"})
    tenant_db.add_all([manager, admin, NamespaceUser(name="alice", roles=[])])
    tenant_db.flush()
    client = route_client(users_mutations, roles=[SimpleNamespace(endpoints=manager.endpoints)])

    resp = client.post(f"/api/v1/users/alice{NS}", data={"roles": "admin"})

    assert resp.status_code == 403
    assert "'admin' role" in resp.json()["detail"]
    assert _user(tenant_db, "alice").roles == []
    # A role within her own access is fine.
    assert client.post(f"/api/v1/users/alice{NS}", data={"roles": "manager"}).status_code == 200


@pytest.mark.cloud_only
def test_update_rejects(client, tenant_db):
    assert client.post(f"/api/v1/users/ghost{NS}", data={"roles": "admin"}).status_code == 404
    assert client.post(f"/api/v1/users/alice{NS}", data={"roles": "nope"}).status_code == 404
    # bob is the only roles:w holder.
    assert client.post(f"/api/v1/users/bob{NS}", data={"roles": "viewer"}).status_code == 423


@pytest.mark.cloud_only
def test_update_locked_when_sso_manages_roles(client, tenant_db):
    tenant_db.add(
        SSOConnection(
            name="okta",
            provider_type="oidc",
            issuer_url="https://idp.example.com/realms/a",
            client_id="c",
            client_secret="s",
            enabled=True,
            role_claim="roles",
            role_map={"g": "admin"},
            role_sync_mode="strict",
        )
    )
    tenant_db.flush()

    assert client.post(f"/api/v1/users/alice{NS}", data={"roles": "admin"}).status_code == 423


@pytest.mark.cloud_only
def test_bulk_delete_guards(client, tenant_db, remove_user):
    resp = client.request(
        "DELETE", f"/api/v1/users/bulk{NS}", json={"names": ["alice", "bob", "ghost"]}
    )

    assert resp.json() == {
        "deleted": ["alice"],
        "errors": {"bob": "Cannot remove yourself", "ghost": "Not found"},
    }
    remove_user.assert_called_once_with("alice", "tenant-a")


@pytest.mark.cloud_only
def test_delete(client, tenant_db, remove_user):
    assert client.delete(f"/api/v1/users/alice{NS}").json() == {
        "message": "User removed from namespace"
    }
    assert _user(tenant_db, "alice") is None
    remove_user.assert_called_once_with("alice", "tenant-a")
    assert client.delete(f"/api/v1/users/alice{NS}").status_code == 404
    assert client.delete(f"/api/v1/users/bob{NS}").status_code == 400


@pytest.mark.cloud_only
def test_delete_last_roles_writer_is_locked(client, tenant_db):
    tenant_db.add(
        NamespaceUser(name="carol", roles=[tenant_db.query(Role).filter_by(name="admin").one()])
    )
    tenant_db.flush()
    tenant_db.delete(_user(tenant_db, "bob"))
    tenant_db.flush()

    assert client.delete(f"/api/v1/users/carol{NS}").status_code == 423


def test_delete_all_refused_while_someone_holds_roles_write(client):
    assert client.delete(f"/api/v1/users{NS}").status_code == 423


@pytest.mark.cloud_only
def test_delete_failure_hides_exception_text(client, tenant_db, monkeypatch):
    def boom():
        raise RuntimeError("psycopg: password=s3cr3t")

    monkeypatch.setattr(tenant_db, "commit", boom)
    # The dev console renderer prints frame locals with exc_info, including the
    # rolled-back (deleted) NamespaceUser, which raises on access. Not under test.
    monkeypatch.setattr("tenant.services.namespace_user_service.logger", MagicMock())

    resp = client.delete(f"/api/v1/users/alice{NS}")

    assert resp.status_code == 500
    assert "s3cr3t" not in resp.text
