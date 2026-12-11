"""POST /api/v1/invitations/accept claims the invitation exactly once."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from root.dependencies import get_root_db
from root.models.Invitation import Invitation
from root.routes.v1.invitations import router
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User
from shared.security.auth import configure_auth, get_root_db_session

pytestmark = pytest.mark.unit


@pytest.fixture
def invitee(root_db):
    user = User(name="bob", email="bob@example.com", email_verified=True)
    root_db.add(user)
    root_db.commit()
    return user


@pytest.fixture
def invitation(root_db, tenant_db, sample_namespace, invitee, sample_user):
    # The inviter must still be a member: a deleted one no longer vouches.
    tenant_db.add(NamespaceUser(name=sample_user.name, user_id=sample_user.id))
    tenant_db.commit()
    inv = Invitation(
        invited_by_id=sample_user.id,
        token="tok-1",
        invited_name=invitee.email,
        namespace_name=sample_namespace.name,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    root_db.add(inv)
    root_db.commit()
    return inv


@pytest.fixture
def accept(root_db, tenant_db, make_token, secret_key, invitee):
    @contextmanager
    def fake_session_scope(_name):
        yield tenant_db

    configure_auth(secret_key, "test-internal-secret")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {make_token(invitee.id)}"}
    with (
        patch("root.services.invitation_claim.session_scope", side_effect=fake_session_scope),
        patch("shared.security.jwt.is_token_blacklisted", return_value=False),
    ):
        yield lambda: client.post(
            "/api/v1/invitations/accept", data={"token": "tok-1"}, headers=headers
        )


def _members(tenant_db) -> int:
    return tenant_db.query(NamespaceUser).filter_by(name="bob").count()


def test_accept_marks_invitation_used_with_timestamp(accept, invitation, root_db, tenant_db):
    response = accept()

    assert response.status_code == 200
    root_db.refresh(invitation)
    assert invitation.used is True
    assert invitation.used_at is not None
    assert _members(tenant_db) == 1


def test_second_accept_is_refused(accept, invitation, tenant_db):
    assert accept().status_code == 200

    assert accept().status_code == 400
    assert _members(tenant_db) == 1


def test_claim_loses_when_row_is_taken_after_the_read(accept, invitation, root_db, tenant_db):
    """The race: another request claims the row between this request's read
    and its UPDATE. Only the conditional UPDATE can notice."""

    def claim_first(state):
        if state.is_update:
            state.session.connection().execute(text("UPDATE invitations SET used = 1"))

    event.listen(root_db, "do_orm_execute", claim_first)
    try:
        response = accept()
    finally:
        event.remove(root_db, "do_orm_execute", claim_first)

    assert response.status_code == 400
    assert _members(tenant_db) == 0
    assert root_db.get(Invitation, invitation.id).used_at is None


def _invite_with_role(root_db, tenant_db, sample_namespace, invitee, inviter, role_endpoints):
    role = Role(name="ops", endpoints=role_endpoints)
    tenant_db.add(role)
    tenant_db.commit()
    inv = Invitation(
        token="tok-1",
        invited_name=invitee.email,
        namespace_name=sample_namespace.name,
        expires_at=datetime.now(UTC) + timedelta(days=1),
        roles=["ops"],
        invited_by_id=inviter.id,
    )
    root_db.add(inv)
    root_db.commit()
    return inv


def test_accept_refuses_role_the_inviter_no_longer_holds(
    accept, root_db, tenant_db, sample_namespace, invitee, sample_user
):
    # The inviter now only reads hosts; the invited role writes them.
    reader = Role(name="reader", endpoints={"hosts": "r"})
    tenant_db.add_all(
        [reader, NamespaceUser(name=sample_user.name, user_id=sample_user.id, roles=[reader])]
    )
    inv = _invite_with_role(
        root_db, tenant_db, sample_namespace, invitee, sample_user, {"hosts": "rw"}
    )

    response = accept()

    assert response.status_code == 403
    assert _members(tenant_db) == 0
    root_db.refresh(inv)
    assert inv.used is False


def test_accept_refuses_when_inviter_left(
    accept, root_db, tenant_db, sample_namespace, invitee, sample_user
):
    _invite_with_role(root_db, tenant_db, sample_namespace, invitee, sample_user, {"hosts": "r"})

    assert accept().status_code == 403
    assert _members(tenant_db) == 0


def test_accept_allows_role_the_inviter_still_holds(
    accept, root_db, tenant_db, sample_namespace, invitee, sample_user
):
    manager = Role(name="manager", endpoints={"hosts": "rw"})
    tenant_db.add_all(
        [manager, NamespaceUser(name=sample_user.name, user_id=sample_user.id, roles=[manager])]
    )
    _invite_with_role(root_db, tenant_db, sample_namespace, invitee, sample_user, {"hosts": "r"})

    assert accept().status_code == 200
    assert _members(tenant_db) == 1


def test_legacy_mixed_case_invited_email_still_matches(accept, invitation, root_db, tenant_db):
    invitation.invited_name = "Bob@Example.COM"
    root_db.commit()

    assert accept().status_code == 200
    assert _members(tenant_db) == 1
