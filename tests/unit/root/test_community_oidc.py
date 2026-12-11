"""Community instance OIDC login: provider list and who may sign in."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from root.models.Invitation import Invitation
from root.routes.v1 import oauth as oauth_routes
from root.services import oauth_users
from root.services.oauth_users import find_or_create_user
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User

pytestmark = pytest.mark.unit

EMAIL = "new@corp.com"


def _providers(monkeypatch):
    monkeypatch.setattr(oauth_routes, "_PROVIDERS", {})
    oauth_routes._register_providers()
    return oauth_routes._PROVIDERS


@pytest.fixture
def idp_env(monkeypatch):
    monkeypatch.setenv("OAUTH_OIDC_METADATA_URL", "https://idp/.well-known/openid-configuration")
    monkeypatch.setenv("OAUTH_OIDC_CLIENT_ID", "cid")
    monkeypatch.setenv("OAUTH_OIDC_CLIENT_SECRET", "sec")
    monkeypatch.setenv("OAUTH_OIDC_DISPLAY_NAME", "Corp SSO")
    monkeypatch.setenv("OAUTH_GOOGLE_CLIENT_ID", "g")
    monkeypatch.setenv("OAUTH_GOOGLE_CLIENT_SECRET", "g")


def test_community_lists_only_oidc(community, idp_env, monkeypatch):
    assert _providers(monkeypatch) == {"oidc": {"name": "Corp SSO", "provider_type": "oidc"}}


@pytest.mark.cloud_only
def test_cloud_never_lists_oidc(idp_env, monkeypatch):
    assert set(_providers(monkeypatch)) == {"google"}


@pytest.fixture
def ns(community, root_db, tenant_db):
    row = Namespace(name="community", createdBy="system")
    root_db.add(row)
    root_db.commit()

    @contextmanager
    def fake_scope(_name):
        yield tenant_db

    with (
        patch("root.services.invitation_claim.session_scope", side_effect=fake_scope),
        patch("root.services.oauth_users.session_scope", side_effect=fake_scope),
        patch("root.services.invitation_claim.NamespaceCache.invalidate_user"),
    ):
        yield row


def _invite(root_db, ns, tenant_db, **kw):
    inviter = User(name="inviter", email="inviter@example.com")
    root_db.add(inviter)
    root_db.commit()
    tenant_db.add(NamespaceUser(name="inviter", user_id=inviter.id))
    tenant_db.commit()
    root_db.add(
        Invitation(
            token="tok",
            invited_name=EMAIL,
            namespace_name=ns.name,
            expires_at=kw.pop("expires_at", datetime.now(UTC) + timedelta(days=1)),
            roles=["invited"],
            invited_by_id=inviter.id,
            **kw,
        )
    )
    root_db.commit()


def test_unknown_email_with_default_role_joins(ns, root_db, tenant_db, monkeypatch):
    monkeypatch.setenv("OAUTH_OIDC_DEFAULT_ROLE", "viewer")
    tenant_db.add(Role(name="viewer"))
    tenant_db.commit()

    user, is_new = find_or_create_user(root_db, EMAIL, "New", "oidc", "sub-1")

    assert is_new and user.email_verified and user.password is None
    assert user.oauth_provider_sub == "sub-1"
    member = tenant_db.query(NamespaceUser).one()
    assert (member.user_id, [r.name for r in member.roles]) == (user.id, ["viewer"])
    assert [n.name for n in user.namespaces] == ["community"]


def test_unknown_email_with_invite_joins_with_invite_roles(ns, root_db, tenant_db, monkeypatch):
    monkeypatch.delenv("OAUTH_OIDC_DEFAULT_ROLE", raising=False)
    tenant_db.add(Role(name="invited"))
    tenant_db.commit()
    _invite(root_db, ns, tenant_db)

    user, is_new = find_or_create_user(root_db, EMAIL, "New", "oidc", "sub-1")

    assert is_new and user.oauth_provider_sub == "sub-1"
    assert [r.name for r in tenant_db.query(NamespaceUser).filter_by(name="New").one().roles] == [
        "invited"
    ]
    assert root_db.query(Invitation).one().used is True


@pytest.mark.parametrize("role", [None, "missing"])
def test_unknown_email_without_role_or_invite_403(ns, root_db, monkeypatch, role):
    if role:
        monkeypatch.setenv("OAUTH_OIDC_DEFAULT_ROLE", role)
    else:
        monkeypatch.delenv("OAUTH_OIDC_DEFAULT_ROLE", raising=False)

    with pytest.raises(HTTPException) as exc:
        find_or_create_user(root_db, EMAIL, "New", "oidc", "sub-1")

    assert (exc.value.status_code, exc.value.detail) == (403, "sso_signup_not_allowed")
    assert root_db.query(User).filter_by(email=EMAIL).first() is None


def test_expired_invite_does_not_count(ns, root_db, tenant_db, monkeypatch):
    monkeypatch.delenv("OAUTH_OIDC_DEFAULT_ROLE", raising=False)
    _invite(root_db, ns, tenant_db, expires_at=datetime.now(UTC) - timedelta(days=1))

    with pytest.raises(HTTPException) as exc:
        find_or_create_user(root_db, EMAIL, "New", "oidc", "sub-1")

    assert exc.value.detail == "sso_signup_not_allowed"


def _existing(root_db, **kw):
    u = User(name="old", email="old@corp.com", email_verified=False, **kw)
    root_db.add(u)
    root_db.commit()
    return u


def test_known_email_with_matching_sub_signs_in(ns, root_db):
    u = _existing(root_db, password="hash", oauth_provider="oidc", oauth_provider_sub="s1")

    user, is_new = find_or_create_user(root_db, u.email, "Old", "oidc", "s1")

    assert (user.id, is_new) == (u.id, False)
    assert user.password == "hash" and user.token_version == 0


def test_known_email_without_password_or_sub_links_and_stores_sub(ns, root_db):
    u = _existing(root_db, password=None)

    user, _ = find_or_create_user(root_db, u.email, "Old", "oidc", "s1")

    assert (user.id, user.oauth_provider, user.oauth_provider_sub) == (u.id, "oidc", "s1")


@pytest.mark.parametrize(
    "kw,sub",
    [
        ({"password": "hash"}, "s1"),
        ({"password": "hash", "oauth_provider": "oidc", "oauth_provider_sub": "other"}, "s1"),
        ({"password": None, "oauth_provider": "google", "oauth_provider_sub": "g1"}, "s1"),
    ],
)
def test_known_email_conflict_is_403_and_untouched(ns, root_db, kw, sub):
    u = _existing(root_db, **kw)

    with pytest.raises(HTTPException) as exc:
        find_or_create_user(root_db, u.email, "Old", "oidc", sub)

    assert (exc.value.status_code, exc.value.detail) == (403, "sso_account_conflict")
    root_db.refresh(u)
    assert (u.password, u.oauth_provider_sub, u.email_verified) == (
        kw["password"],
        kw.get("oauth_provider_sub"),
        False,
    )


def test_community_never_claims_unverified_accounts(ns, root_db):
    u = _existing(root_db, password=None)
    with patch.object(oauth_users, "_claim_unverified_account") as claim:
        find_or_create_user(root_db, u.email, "Old", "oidc", "s1")
    claim.assert_not_called()


@pytest.mark.parametrize("verified,expected", [(True, "a@corp.com"), (False, None), (None, None)])
async def test_oidc_identity_needs_a_verified_email(verified, expected):
    from shared.security.social_oauth import verified_identity

    claims = {"email": "a@corp.com", "email_verified": verified, "sub": "s", "name": "A"}

    email, _, sub = await verified_identity("oidc", None, {}, claims)

    assert (email, sub) == (expected, "s")


def test_mixed_case_idp_email_hits_the_conflict_rule(ns, root_db):
    _existing(root_db, password="hash")

    with pytest.raises(HTTPException) as exc:
        find_or_create_user(root_db, "Old@Corp.com ", "Old", "oidc", "s1")

    assert exc.value.detail == "sso_account_conflict"
    assert root_db.query(User).count() == 1


def test_mixed_case_idp_email_matches_lowercase_invite(ns, root_db, tenant_db):
    tenant_db.add(Role(name="invited"))
    tenant_db.commit()
    _invite(root_db, ns, tenant_db)

    user, is_new = find_or_create_user(root_db, "New@Corp.com", "New", "oidc", "s1")

    assert is_new and user.email == EMAIL
    assert root_db.query(Invitation).one().used is True


def test_changed_oidc_settings_apply_to_the_next_app(community, idp_env, monkeypatch):
    _providers(monkeypatch)
    first = oauth_routes.oauth.create_client("oidc")
    monkeypatch.setenv("OAUTH_OIDC_CLIENT_ID", "other")

    oauth_routes._register_providers()

    assert (first.client_id, oauth_routes.oauth.create_client("oidc").client_id) == ("cid", "other")


def test_disabled_account_gets_no_stored_sub(ns, root_db):
    u = _existing(root_db, password=None, disabled_at=datetime.now(UTC))

    with pytest.raises(HTTPException) as exc:
        find_or_create_user(root_db, u.email, "Old", "oidc", "s1")

    assert exc.value.detail == "Account disabled"
    root_db.refresh(u)
    assert u.oauth_provider_sub is None


def test_oidc_matches_legacy_mixed_case_invited_email(ns, root_db, tenant_db, monkeypatch):
    monkeypatch.delenv("OAUTH_OIDC_DEFAULT_ROLE", raising=False)
    tenant_db.add(Role(name="invited"))
    tenant_db.commit()
    _invite(root_db, ns, tenant_db)
    root_db.query(Invitation).update({"invited_name": "New@Corp.COM"})
    root_db.commit()

    user, is_new = find_or_create_user(root_db, EMAIL, "New", "oidc", "sub-1")

    assert is_new and root_db.query(Invitation).one().used is True


def test_root_commit_failure_drops_the_tenant_member(ns, root_db, tenant_db, monkeypatch):
    monkeypatch.setenv("OAUTH_OIDC_DEFAULT_ROLE", "viewer")
    tenant_db.add(Role(name="viewer"))
    tenant_db.commit()

    def boom():
        raise RuntimeError("root down")

    monkeypatch.setattr(root_db, "commit", boom)
    with pytest.raises(RuntimeError):
        find_or_create_user(root_db, EMAIL, "New", "oidc", "sub-1")

    assert tenant_db.query(NamespaceUser).count() == 0
