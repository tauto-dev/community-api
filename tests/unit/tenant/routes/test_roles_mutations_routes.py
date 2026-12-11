"""Roles write paths: create, update, bulk delete, delete, delete all."""

import json
from types import SimpleNamespace

import pytest

from shared.models.Role import Role
from shared.security.delegation import grantable_flags
from tenant.routes.v1 import roles_mutations

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"


@pytest.fixture
def client(route_client, tenant_db):
    tenant_db.add_all(
        [Role(name="admin", endpoints={"roles": "rw"}), Role(name="viewer", endpoints={})]
    )
    tenant_db.flush()
    # The caller ("bob") may grant hosts and roles, nothing on sso.
    return route_client(roles_mutations, roles=[Role(name="ops", endpoints=BOB)])


BOB = {"hosts": "rwd", "roles": "rw"}


def _role(tenant_db, name):
    tenant_db.expire_all()
    return tenant_db.query(Role).filter_by(name=name).first()


def test_create(client, tenant_db):
    resp = client.post(
        f"/api/v1/roles{NS}", data={"name": "ops", "endpoints": json.dumps({"hosts": "rw"})}
    )

    assert resp.status_code == 201, resp.text
    role = _role(tenant_db, "ops")
    assert role.endpoints["hosts"] == "rw"
    assert role.createdBy == "bob"


def test_create_with_bad_json_falls_back_to_no_access(client, tenant_db):
    assert (
        client.post(f"/api/v1/roles{NS}", data={"name": "x", "endpoints": "{"}).status_code == 201
    )
    assert not any(_role(tenant_db, "x").endpoints.values())


def test_create_rejects(client):
    assert client.post(f"/api/v1/roles{NS}", data={"name": "viewer"}).status_code == 409
    bad = json.dumps({"hosts": "zz"})
    assert (
        client.post(f"/api/v1/roles{NS}", data={"name": "x", "endpoints": bad}).status_code == 400
    )


def test_create_failure_hides_exception_text(client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("psycopg: password=s3cr3t")

    monkeypatch.setattr("tenant.services.role_service.record_version", boom)

    resp = client.post(f"/api/v1/roles{NS}", data={"name": "ops"})

    assert resp.status_code == 500
    assert "s3cr3t" not in resp.text


def test_update(client, tenant_db):
    resp = client.post(
        f"/api/v1/roles/viewer{NS}",
        data={"description": "d", "endpoints": json.dumps({"hosts": "r"})},
    )

    assert resp.status_code == 200, resp.text
    role = _role(tenant_db, "viewer")
    assert (role.description, role.endpoints["hosts"], role.updatedBy) == ("d", "r", "bob")


def test_update_rejects(client):
    assert client.post(f"/api/v1/roles/missing{NS}", data={}).status_code == 404
    assert client.post(f"/api/v1/roles/viewer{NS}", data={"endpoints": "{"}).status_code == 400
    # The admin role must keep roles:rw.
    resp = client.post(f"/api/v1/roles/admin{NS}", data={"endpoints": json.dumps({"roles": "r"})})
    assert resp.status_code == 400


def test_bulk_delete_skips_builtin(client, tenant_db):
    resp = client.request(
        "DELETE", f"/api/v1/roles/bulk{NS}", json={"names": ["viewer", "admin", "x"]}
    )

    assert resp.json() == {
        "deleted": ["viewer"],
        "errors": {"admin": "Cannot delete built-in role", "x": "Not found"},
    }


def test_delete(client):
    assert client.delete(f"/api/v1/roles/viewer{NS}").json() == {"message": "Role deleted"}
    assert client.delete(f"/api/v1/roles/viewer{NS}").status_code == 404
    assert client.delete(f"/api/v1/roles/admin{NS}").status_code == 403


def test_delete_all_keeps_admin(client, tenant_db):
    assert client.delete(f"/api/v1/roles{NS}").json() == {"message": "Roles deleted successfully"}
    assert _role(tenant_db, "viewer") is None
    assert _role(tenant_db, "admin") is not None


def test_create_cannot_grant_more_than_the_caller_has(client, tenant_db):
    resp = client.post(
        f"/api/v1/roles{NS}", data={"name": "x", "endpoints": json.dumps({"sso": "rw"})}
    )

    assert resp.status_code == 403
    assert "sso:r, sso:w" in resp.json()["detail"]
    assert _role(tenant_db, "x") is None


def test_update_keeps_or_lowers_flags_the_caller_lacks_but_never_adds(client, tenant_db):
    tenant_db.add(Role(name="sec", endpoints={"sso": "rw"}))
    tenant_db.flush()

    def post(endpoints):
        return client.post(f"/api/v1/roles/sec{NS}", data={"endpoints": json.dumps(endpoints)})

    assert post({"sso": "rw", "hosts": "r"}).status_code == 200  # keep + add what bob has
    assert post({"sso": "r"}).status_code == 200  # lower
    assert post({"sso": "rw"}).status_code == 403  # raise back: bob has no sso
    assert _role(tenant_db, "sec").endpoints["sso"] == "r"


def test_api_token_caps_what_the_caller_may_grant():
    token = SimpleNamespace(permissions={"hosts": ["read"], "sso": ["read", "write"]})
    roles = [Role(name="ops", endpoints=BOB)]

    assert grantable_flags(roles) == {"hosts": "rwd", "roles": "rw"}
    assert grantable_flags(roles, token) == {"hosts": "r"}
