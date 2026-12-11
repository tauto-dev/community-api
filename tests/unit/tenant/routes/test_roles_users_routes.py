"""Roles and namespace-users routes return the documented response shapes."""

import pytest

from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User
from tenant.routes.v1 import roles, users

pytestmark = pytest.mark.unit


@pytest.fixture
def seeded(tenant_db):
    admin = Role(name="admin", endpoints={"projects": "rwd"})
    tenant_db.add_all([admin, NamespaceUser(name="alice", user_id=42, roles=[admin])])
    tenant_db.flush()


def test_role_list_and_detail(route_client, seeded):
    client = route_client(roles)

    listed = client.get("/api/v1/roles?namespace=tenant-a")
    assert listed.status_code == 200, listed.text
    assert "endpoints" not in listed.json()["data"][0]

    detail = client.get("/api/v1/roles/admin?namespace=tenant-a")
    assert detail.status_code == 200, detail.text
    assert detail.json()["data"]["endpoints"] == {"projects": "rwd"}


@pytest.fixture
def users_client(route_client, root_db, monkeypatch):
    monkeypatch.setattr(users, "get_root_db_session", lambda: iter([root_db]))
    return route_client(users)


def test_user_list_roles_and_sso_badge(users_client, root_db, tenant_db, seeded, count_queries):
    root_db.add(User(name="alice", email="a@example.com", oauth_provider="keycloak"))
    root_db.flush()

    def get() -> dict:
        tenant_db.expire_all()
        resp = users_client.get("/api/v1/users?namespace=tenant-a")
        assert resp.status_code == 200, resp.text
        return resp.json()

    [row] = get()["data"]
    assert row == {
        "id": row["id"],
        "user_id": 42,  # the account id, for admin actions such as reset links
        "name": "alice",
        "is_active": True,
        "roles": ["admin"],
        "ssoManaged": True,
    }

    # Regression: roles were lazy-loaded once per user row (N+1).
    with count_queries() as one:
        get()
    tenant_db.add_all([NamespaceUser(name=f"u{i}", roles=[]) for i in range(4)])
    tenant_db.flush()
    with count_queries() as five:
        get()
    assert len(five) == len(one)


def test_user_detail(users_client, seeded):
    resp = users_client.get("/api/v1/users/alice?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["roles"] == ["admin"]
