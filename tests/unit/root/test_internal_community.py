"""Tenant -> root account removal in community (X-Internal-Secret)."""

from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.routes.v1.internal_community import router
from shared.models.User import User
from shared.security.auth import configure_auth

pytestmark = pytest.mark.unit

HEADERS = {"X-Internal-Secret": "test-internal-secret"}


@pytest.fixture
def client(root_db, secret_key):
    configure_auth(secret_key, "test-internal-secret")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    return TestClient(app)


def test_requires_internal_secret(client, sample_user):
    assert client.delete(f"/internal/v1/community/users/{sample_user.id}").status_code in (401, 403)


def test_deletes_account_as_admin_removal(client, sample_user):
    with patch("root.services.account_deletion.delete_own_account") as delete:
        r = client.delete(f"/internal/v1/community/users/{sample_user.id}", headers=HEADERS)
    assert r.status_code == 200
    assert delete.call_args.kwargs == {"removed_by_admin": True}


def test_unknown_account_is_404_with_its_own_code(client):
    r = client.delete("/internal/v1/community/users/99999", headers=HEADERS)
    assert (r.status_code, r.json()["detail"]) == (404, "user_not_found")


def test_removal_is_audited_with_the_actor_the_tenant_passes(client, root_db, sample_user):
    from root.models.AdminAuditEvent import AdminAuditEvent

    other = User(name="boss", email="boss@example.com", password="x")
    root_db.add(other)
    root_db.commit()
    with patch("root.services.account_deletion.delete_own_account"):
        client.delete(
            f"/internal/v1/community/users/{sample_user.id}?actor_id={other.id}", headers=HEADERS
        )
    ev = root_db.query(AdminAuditEvent).filter_by(action="community.member_removed").one()
    assert (ev.actor_user_id, ev.target_id) == (other.id, str(sample_user.id))


def test_last_admin_is_409(client, sample_user):
    err = HTTPException(409, "last_admin")
    with patch("root.services.account_deletion.delete_own_account", side_effect=err):
        r = client.delete(f"/internal/v1/community/users/{sample_user.id}", headers=HEADERS)
    assert r.status_code == 409
