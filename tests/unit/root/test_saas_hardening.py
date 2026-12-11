"""SaaS hardening: bugs that exist in both the cloud and community editions."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from test_auth_routes import _build_auth_client

from root.models.Invitation import Invitation
from root.services.invitation_claim import INVITER_REFUSAL, claim_invitation
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User

pytestmark = pytest.mark.unit

PW = "strongpassword123"
FORM = {"email": "alice@example.com", "password": PW, "name": "alice"}


@pytest.fixture(autouse=True)
def tenant_scope(tenant_db):
    @contextmanager
    def fake_scope(_name):
        yield tenant_db

    with (
        patch("root.services.invitation_claim.session_scope", side_effect=fake_scope),
        patch("root.services.invitation_claim.NamespaceCache.invalidate_user"),
        patch("root.routes.v1.auth.NamespaceCache.invalidate_user"),
    ):
        yield


def _invite(root_db, ns, **kw):
    root_db.add(
        Invitation(
            token="tok",
            invited_name=kw.pop("invited_name", "bob@example.com"),
            namespace_name=ns.name,
            expires_at=datetime.now(UTC) + timedelta(days=1),
            roles=["user"],
            **kw,
        )
    )
    root_db.commit()


# ── (a) inviter deleted ───────────────────────────────────────────


def test_claim_refused_when_inviter_deleted(root_db, tenant_db, sample_namespace):
    tenant_db.add(Role(name="user", endpoints={"hosts": "r"}))
    invitee = User(name="bob", email="bob@example.com", email_verified=True)
    root_db.add(invitee)
    root_db.commit()
    _invite(root_db, sample_namespace, invited_by_id=None)

    with pytest.raises(HTTPException) as exc:
        claim_invitation(root_db, "tok", invitee)

    assert exc.value.status_code == 403
    assert exc.value.detail == INVITER_REFUSAL
    assert tenant_db.query(NamespaceUser).filter_by(name="bob").count() == 0
    assert root_db.query(Invitation).one().used is False


@pytest.fixture
def community_client(community, root_db, secret_key):
    root_db.add(Namespace(name="community", createdBy="system"))
    root_db.commit()
    with (
        patch("root.services.community_registration.TenantProvisioner") as prov,
        patch("root.services.community_registration.try_advisory_lock") as lock,
        _build_auth_client(root_db, secret_key) as c,
    ):

        @contextmanager
        def won(_db, _key):
            yield True

        lock.side_effect = won
        c.prov = prov
        yield c


def test_community_register_refused_when_inviter_deleted(community_client, root_db):
    ns = root_db.query(Namespace).one()
    _invite(root_db, ns, invited_name="bob", invited_by_id=None)
    root_db.add(User(name="first", email="first@example.com", password="x"))
    root_db.commit()

    r = community_client.post(
        "/api/v1/auth/register",
        data={**FORM, "name": "bob", "email": "bob@example.com", "invitation_token": "tok"},
    )

    assert r.status_code == 403
    assert r.json()["detail"] == "invitation_invalid"
    assert root_db.query(User).filter_by(name="bob").count() == 0


# ── (b) 2FA partial token ─────────────────────────────────────────


def test_login_with_required_2fa_returns_challenge_not_500(root_db, secret_key, sample_namespace):
    sample_namespace.require_2fa = True
    root_db.commit()
    with _build_auth_client(root_db, secret_key) as c:
        r = c.post(
            "/api/v1/auth/login",
            data={"email": "test@example.com", "password": "testpassword123"},
        )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["requires_2fa_setup"] is True
    assert body["partial_token"]
    assert body["username"] == "testuser"


def test_community_register_with_required_2fa_returns_challenge(community_client, root_db):
    root_db.query(Namespace).one().require_2fa = True
    root_db.commit()

    r = community_client.post("/api/v1/auth/register", data=FORM)

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["requires_2fa_setup"] is True
    assert body["partial_token"]


# ── (d) orphan tenant row ─────────────────────────────────────────


def test_root_commit_failure_cleans_tenant_member(root_db, tenant_db, sample_namespace):
    tenant_db.add(Role(name="user", endpoints={}))
    invitee = User(name="bob", email="bob@example.com", email_verified=True)
    root_db.add(invitee)
    root_db.commit()
    inviter = NamespaceUser(name="boss", user_id=None, roles=[])
    tenant_db.add(inviter)
    tenant_db.commit()
    _invite(root_db, sample_namespace, invited_by_id=1)

    with (
        patch("root.services.invitation_claim.find_member", return_value=inviter),
        patch.object(root_db, "commit", side_effect=RuntimeError("root down")),
        pytest.raises(HTTPException) as exc,
    ):
        claim_invitation(root_db, "tok", invitee)

    assert exc.value.status_code == 500
    assert tenant_db.query(NamespaceUser).filter_by(name="bob").count() == 0


def test_first_user_root_commit_failure_cleans_tenant_member(community_client, root_db, tenant_db):
    def seed(ns_name, name, user_id):
        tenant_db.add(NamespaceUser(name=name, user_id=user_id))
        tenant_db.commit()

    community_client.prov.return_value.create_initial_admin.side_effect = seed
    with (
        patch.object(root_db, "commit", side_effect=RuntimeError("root down")),
        pytest.raises(RuntimeError),
    ):
        community_client.post("/api/v1/auth/register", data=FORM)

    assert tenant_db.query(NamespaceUser).filter_by(name="alice").count() == 0


# ── (e) duplicate sign-up race ────────────────────────────────────


def _boom(*_a, **_k):
    raise IntegrityError("INSERT", {}, Exception("duplicate key"))


def test_register_integrity_error_409_cloud(root_db, secret_key, monkeypatch):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    monkeypatch.setattr(root_db, "commit", _boom)
    with _build_auth_client(root_db, secret_key) as c:
        r = c.post("/api/v1/auth/register", data=FORM)

    assert r.status_code == 409
    assert r.json()["detail"] == "Email already exists"


def test_register_integrity_error_409_community(community_client, root_db, monkeypatch):
    def flush_new_user(*_a, **_k):
        if any(isinstance(o, User) for o in root_db.new):
            _boom()

    monkeypatch.setattr(root_db, "flush", flush_new_user)

    r = community_client.post("/api/v1/auth/register", data=FORM)

    assert r.status_code == 409
    assert r.json()["detail"] == "Email already exists"
