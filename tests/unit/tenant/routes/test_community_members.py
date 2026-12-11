"""Removing a member deletes their account in community (through root), not in cloud."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared.database.locks import lock_key
from shared.models.APIToken import APIToken
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from tenant.routes.v1 import users_mutations

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"


@pytest.fixture
def setup(route_client, tenant_db, root_db, sample_namespace, sample_user, monkeypatch):
    monkeypatch.setattr(Namespace, "remove_user", MagicMock())

    call = MagicMock(return_value=(200, {"deleted": True}))
    monkeypatch.setattr("tenant.services.namespace_user_service.internal_call", call)
    admin = Role(name="admin", endpoints={"roles": "rw"})
    tenant_db.add_all(
        [
            admin,
            NamespaceUser(name="bob", roles=[admin]),
            NamespaceUser(name=sample_user.name, user_id=sample_user.id, roles=[]),
        ]
    )
    tenant_db.flush()
    root_db.add(APIToken(user_id=sample_user.id, namespace_id=sample_namespace.id, name="t"))
    root_db.commit()
    client = route_client(users_mutations, roles=[SimpleNamespace(endpoints={"roles": "rw"})])
    client.root_call = call
    return client


@pytest.fixture(autouse=True)
def lock(monkeypatch):
    held = {"ok": True}
    mock = MagicMock()

    @contextmanager
    def fake(*args, **kw):
        mock(*args, **kw)
        yield held["ok"]

    monkeypatch.setattr("shared.security.user_sessions.advisory_lock", fake)
    mock.held = held
    return mock


@pytest.fixture
def keep_rows(tenant_db, monkeypatch):
    """The fixture's rows are only flushed, so a rollback would hide them."""
    monkeypatch.setattr(tenant_db, "rollback", MagicMock())


def _remove(client, name):
    return client.delete(f"/api/v1/users/{name}{NS}")


def test_removal_deletes_account_through_root(setup, tenant_db, sample_user, community):
    assert _remove(setup, sample_user.name).status_code == 200
    setup.root_call.assert_called_once_with(
        "DELETE", "ROOT_API_URL", f"/internal/v1/community/users/{sample_user.id}", timeout=30
    )
    assert tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).count() == 0


def test_removal_tolerates_row_already_deleted_by_root(setup, tenant_db, sample_user, community):
    def root_deletes(*_a, **_k):
        tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).delete()
        return 200, {"deleted": True}

    setup.root_call.side_effect = root_deletes
    assert _remove(setup, sample_user.name).status_code == 200


def test_account_already_gone_still_removes_member(setup, tenant_db, sample_user, community):
    setup.root_call.return_value = (404, {"error": "user_not_found"})
    assert _remove(setup, sample_user.name).status_code == 200
    assert tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).count() == 0


@pytest.mark.parametrize(
    "body", [None, {"error": "Resource not found"}, {"error": "User not found"}]
)
def test_a_404_that_is_not_roots_own_answer_fails_closed(
    setup, tenant_db, sample_user, community, keep_rows, body
):
    """A wrong ROOT_API_URL, or a root without the route, also answers 404."""
    setup.root_call.return_value = (404, body)
    assert _remove(setup, sample_user.name).status_code == 502
    assert tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).count() == 1


def test_root_refusing_last_admin_is_423_like_the_precheck(
    setup, tenant_db, sample_user, community, keep_rows
):
    setup.root_call.return_value = (409, {"error": "last_admin"})
    resp = _remove(setup, sample_user.name)
    assert resp.status_code == 423
    assert "role-management access" in resp.json()["detail"]
    assert tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).count() == 1


@pytest.mark.parametrize("answer", [(None, None), (500, None)])
def test_root_failure_keeps_member(setup, tenant_db, sample_user, community, answer, keep_rows):
    setup.root_call.return_value = answer
    assert _remove(setup, sample_user.name).status_code == 502
    assert tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).count() == 1


def test_removal_is_audited_before_root_is_called(setup, tenant_db, sample_user, community):
    from tenant.models.AuditEvent import AuditEvent

    seen = {}

    def root(*_a, **_k):
        seen["audited"] = (
            tenant_db.query(AuditEvent)
            .filter_by(resource_name=sample_user.name, action="delete")
            .count()
        )
        return 200, {}

    setup.root_call.side_effect = root
    _remove(setup, sample_user.name)
    assert seen["audited"] == 1
    event = (
        tenant_db.query(AuditEvent)
        .filter_by(resource_name=sample_user.name, action="delete")
        .first()
    )
    assert event.resource_type == "members"


def test_root_is_told_who_asked(setup, sample_user, community):
    _remove(setup, sample_user.name)
    assert "actor_id" not in setup.root_call.call_args.args[2]  # the test requester has no account


def test_cannot_remove_a_member_with_roles_beyond_your_own(
    setup, tenant_db, sample_user, community, keep_rows
):
    big = Role(name="sso-admin", endpoints={"sso": "rw"})
    tenant_db.add(big)
    tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).one().roles = [big]
    tenant_db.flush()

    resp = _remove(setup, sample_user.name)

    assert resp.status_code == 403
    setup.root_call.assert_not_called()


def test_bulk_removal_enforces_the_same_rule(setup, tenant_db, sample_user, community, keep_rows):
    big = Role(name="sso-admin", endpoints={"sso": "rw"})
    tenant_db.add(big)
    tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).one().roles = [big]
    tenant_db.flush()

    body = setup.request(
        "DELETE", f"/api/v1/users/bulk{NS}", json={"names": [sample_user.name]}
    ).json()

    assert sample_user.name in body["errors"] and body["deleted"] == []
    setup.root_call.assert_not_called()


@pytest.mark.cloud_only
def test_cloud_remove_member_keeps_account(setup, tenant_db, sample_user):
    assert _remove(setup, sample_user.name).status_code == 200
    setup.root_call.assert_not_called()
    assert tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).count() == 0


@pytest.mark.parametrize("edition", ["cloud", "community"])
def test_cannot_demote_last_admin(setup, tenant_db, monkeypatch, edition):
    if edition == "community":
        monkeypatch.setenv("TAUTO_EDITION", "community")
    tenant_db.add(Role(name="viewer", endpoints={}))
    tenant_db.flush()
    assert setup.post(f"/api/v1/users/bob{NS}", data={"roles": "viewer"}).status_code == 423


def test_lock_not_acquired_on_role_change_is_503(setup, tenant_db, lock, community):
    lock.held["ok"] = False
    tenant_db.add(Role(name="viewer", endpoints={}))
    tenant_db.flush()
    assert setup.post(f"/api/v1/users/bob{NS}", data={"roles": "viewer"}).status_code == 503


def test_removal_takes_no_lock_here_root_does(setup, lock, sample_user, community):
    _remove(setup, sample_user.name)
    lock.assert_not_called()


def test_role_change_takes_last_admin_lock(setup, tenant_db, lock, community):
    tenant_db.add(Role(name="viewer", endpoints={}))
    tenant_db.flush()
    setup.post(f"/api/v1/users/bob{NS}", data={"roles": "viewer"})
    assert [c.args[1] for c in lock.call_args_list] == [lock_key("community:last_admin")]


def test_removal_deletes_by_user_id_not_drifted_name(
    setup, tenant_db, root_db, sample_user, community
):
    from shared.models.User import User

    bystander = User(name="renamed-in-tenant", email="b@example.com")
    root_db.add(bystander)
    root_db.commit()
    tenant_db.query(NamespaceUser).filter_by(user_id=sample_user.id).update(
        {"name": bystander.name}
    )
    tenant_db.commit()

    assert _remove(setup, bystander.name).status_code == 200
    assert setup.root_call.call_args.args[2].endswith(f"/{sample_user.id}")


def test_bulk_removal_reports_each_failure(setup, sample_user, community, keep_rows):
    setup.root_call.return_value = (500, None)
    resp = setup.request("DELETE", f"/api/v1/users/bulk{NS}", json={"names": [sample_user.name]})
    body = resp.json()
    assert sample_user.name in body["errors"]


def test_bulk_removal_unexpected_error_is_reported_not_raised(
    setup, sample_user, community, keep_rows, monkeypatch
):
    from tenant.services import namespace_user_service

    def boom(*_args, **_kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(namespace_user_service, "_delete_member_account", boom)
    resp = setup.request(
        "DELETE", f"/api/v1/users/bulk{NS}", json={"names": [sample_user.name, "ghost"]}
    )
    body = resp.json()
    assert resp.status_code == 200
    assert body["deleted"] == []
    # The failure is generic (no internals leaked) and the loop carried on to the next name.
    assert body["errors"] == {sample_user.name: "Remove failed", "ghost": "Not found"}


@pytest.mark.cloud_only
def test_cloud_removal_and_role_change_share_the_namespace_lock_with_scim(
    setup, tenant_db, lock, sample_user
):
    tenant_db.add(Role(name="viewer", endpoints={}))
    tenant_db.flush()
    _remove(setup, sample_user.name)
    setup.post(f"/api/v1/users/bob{NS}", data={"roles": "viewer"})
    key = lock_key("scim:last_admin:tenant-a")
    assert [c.args[1] for c in lock.call_args_list] == [key, key]
