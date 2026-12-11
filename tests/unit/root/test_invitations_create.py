"""POST /api/v1/invitations: inviting with roles never hands out more than the inviter has."""

from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.routes.v1.invitations import router
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.security.auth import configure_auth, get_root_db_session

pytestmark = pytest.mark.unit


@pytest.fixture
def invite(root_db, tenant_db, make_token, secret_key, sample_user, sample_namespace):
    # sample_namespace already makes sample_user a member. The inviter manages users and can read hosts, nothing else.
    manager = Role(name="manager", endpoints={"namespace_users": "rw", "hosts": "r"})
    tenant_db.add_all(
        [
            manager,
            Role(name="viewer", endpoints={"hosts": "r"}),
            Role(name="admin", endpoints={"hosts": "rwd", "sso": "rw"}),
            NamespaceUser(name=sample_user.name, user_id=sample_user.id, roles=[manager]),
        ]
    )
    tenant_db.commit()

    @contextmanager
    def fake_session_scope(_name):
        yield tenant_db

    configure_auth(secret_key, "test-internal-secret")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {make_token(sample_user.id)}"}
    with (
        patch("root.routes.v1.invitations.session_scope", side_effect=fake_session_scope),
        patch("shared.security.jwt.is_token_blacklisted", return_value=False),
    ):
        yield lambda roles, **extra: client.post(
            "/api/v1/invitations",
            data={
                "namespace": sample_namespace.name,
                "invited_name": "bob",
                "roles": roles,
                **extra,
            },
            headers=headers,
        )


def test_invite_with_a_role_within_your_access(invite):
    assert invite(["viewer"]).status_code == 201


def test_invite_without_roles(invite):
    assert invite([]).status_code == 201


def test_invite_with_a_role_that_grants_more_than_you_have(invite):
    response = invite(["viewer", "admin"])

    assert response.status_code == 403
    assert "'admin' role" in response.json()["detail"] and "sso:r" in response.json()["detail"]


def test_invite_with_an_unknown_role(invite):
    response = invite(["ghost"])

    assert response.status_code == 400
    assert "ghost" in response.json()["detail"]


@pytest.mark.parametrize("hours", [-5, 0, 100_000])
def test_invite_with_an_out_of_range_expiry_is_refused(invite, hours):
    """A negative value made an invite that was born expired; a huge one overflowed."""
    assert invite([], expires_hours=hours).status_code == 422


def test_invited_email_is_stored_stripped_and_lowercase(invite, root_db):
    from root.models.Invitation import Invitation

    assert invite(["viewer"], invited_name="  Bob@Corp.COM ").status_code == 201
    assert root_db.query(Invitation).one().invited_name == "bob@corp.com"


def test_invited_plain_name_is_stored_as_typed(invite, root_db):
    from root.models.Invitation import Invitation

    assert invite(["viewer"], invited_name="Bob").status_code == 201
    assert root_db.query(Invitation).one().invited_name == "Bob"


def test_invited_plain_name_is_stored_stripped(invite, root_db):
    from root.models.Invitation import Invitation

    assert invite(["viewer"], invited_name="  Bob ").status_code == 201
    assert root_db.query(Invitation).one().invited_name == "Bob"


def test_invited_blank_name_is_refused(invite):
    assert invite(["viewer"], invited_name="   ").status_code == 400
