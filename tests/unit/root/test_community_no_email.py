"""Community edition: nothing is emailed, so account changes apply on the spot."""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pyotp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_auth_routes import _build_auth_client

from root.dependencies import get_root_db
from root.models.Invitation import Invitation
from root.routes.v1.account import router as account_router
from root.routes.v1.account_email import router as email_router
from root.routes.v1.invitation_admin import router as invitation_admin_router
from root.routes.v1.user_account_deletion import router as deletion_router
from shared.email import service
from shared.models.User import User
from shared.models.UserTOTP import UserTOTP
from shared.security.auth import configure_auth, get_root_db_session
from shared.security.passwords import hash_password

pytestmark = pytest.mark.unit

PW = "current-password-1"


def _invite(name):
    return {
        "token": f"tok-{name}",
        "invited_name": name,
        "namespace_name": "testnamespace",
        "expires_at": datetime.now(UTC) + timedelta(days=1),
        "roles": [],
    }


H = "/api/v1/users/me"


@pytest.fixture
def client(root_db, sample_user, secret_key, auth_headers):
    configure_auth(secret_key, "test-internal-secret")
    sample_user.password = hash_password(PW)
    root_db.commit()
    app = FastAPI()
    for r in (account_router, email_router, deletion_router):
        app.include_router(r)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    with (
        patch("shared.cache.rate_limit_core.RateLimiter.check", return_value=(True, 5, 0)),
        patch("shared.security.jwt.is_token_blacklisted", return_value=False),
        patch("root.services.account_security.send_otp_password_change_email") as send_pw,
        patch("root.routes.v1.account_email.send_otp_email_change_email") as send_em,
        patch("root.routes.v1.account_email.send_email_changed_notification") as notify,
    ):
        c = TestClient(app)
        c.headers.update(auth_headers)
        c.sent = (send_pw, send_em, notify)
        yield c


def test_email_sender_suppressed(community, monkeypatch):
    monkeypatch.setenv("RESEND_ENABLED", "true")
    monkeypatch.setenv("RESEND_API_KEY", "k")
    with patch("resend.Emails.send", side_effect=lambda *_: pytest.fail("resend")):
        assert service.send_email(to="a@b.c", subject="s", html="h") is False


def test_change_password_immediate(community, client, root_db, sample_user):
    assert client.post(f"{H}/change-password/verify", data={"code": "123456"}).status_code == 404
    r = client.post(
        f"{H}/change-password", data={"current_password": PW, "new_password": "brand-new-pass"}
    )

    assert r.status_code == 200, r.text
    assert r.json() == {"message": "Password changed", "verification_required": False}
    root_db.refresh(sample_user)
    assert sample_user.token_version == 1
    assert not any(m.called for m in client.sent)


def test_change_password_wrong_current_401(community, client):
    r = client.post(
        f"{H}/change-password", data={"current_password": "nope", "new_password": "brand-new-pass"}
    )

    assert r.status_code == 401
    assert r.json()["detail"] == "Current password is incorrect"


def test_change_password_requires_totp_when_enabled(community, client, root_db, sample_user):
    secret = pyotp.random_base32()
    totp = UserTOTP(user_id=sample_user.id, _secret_encrypted="", enabled=True)
    totp.secret = secret
    root_db.add(totp)
    root_db.commit()
    data = {"current_password": PW, "new_password": "brand-new-pass"}

    assert client.post(f"{H}/change-password", data=data).status_code == 401
    bad = client.post(f"{H}/change-password", data={**data, "totp_code": "000000"})
    assert bad.status_code == 401
    ok = client.post(f"{H}/change-password", data={**data, "totp_code": pyotp.TOTP(secret).now()})
    assert ok.status_code == 200, ok.text


def test_change_email_requires_password_and_applies(community, client, root_db, sample_user):
    root_db.add(User(name="other", email="taken@example.com", password="x"))
    root_db.commit()

    verify = client.post(
        f"{H}/change-email/verify", data={"new_email": "n@example.com", "code": "1"}
    )
    assert verify.status_code == 404
    assert client.post(f"{H}/change-email", data={"new_email": "n@example.com"}).status_code == 401
    wrong = client.post(
        f"{H}/change-email", data={"new_email": "n@example.com", "current_password": "no"}
    )
    assert wrong.status_code == 401
    dup = client.post(
        f"{H}/change-email", data={"new_email": "taken@example.com", "current_password": PW}
    )
    assert dup.status_code == 409

    r = client.post(
        f"{H}/change-email", data={"new_email": "New@Example.com", "current_password": PW}
    )

    assert r.status_code == 200, r.text
    assert r.json() == {"message": "Email changed"}
    root_db.refresh(sample_user)
    assert (sample_user.email, sample_user.email_verified, sample_user.token_version) == (
        "new@example.com",
        True,
        1,
    )
    assert not any(m.called for m in client.sent)


def test_delete_account_requires_password(community, client, root_db, sample_user):
    assert client.delete(H).status_code == 401
    assert client.request("DELETE", H, data={"password": "no"}).status_code == 401
    assert root_db.query(User).filter_by(id=sample_user.id).first() is not None

    sample_user.password = None
    root_db.commit()
    r = client.request("DELETE", H, data={"password": PW})
    assert (r.status_code, r.json()["detail"]) == (400, "password_required")


def test_delete_account_with_password_deletes(community, client, root_db, sample_user):
    with (
        patch("root.services.account_deletion.NamespaceCache.invalidate_user"),
        patch("root.services.account_deletion.invalidate_otp"),
        patch("root.services.account_deletion.community_admin_lock", nullcontext),
        patch("root.services.account_deletion.roles_write_holders", return_value={"other"}),
        patch("root.services.account_deletion.session_scope", return_value=MagicMock()),
    ):
        r = client.request("DELETE", H, data={"password": PW})

    assert r.status_code == 200, r.text
    assert root_db.query(User).filter_by(id=sample_user.id).first() is None


def test_identify_has_otp_false(community, root_db, sample_user, secret_key, monkeypatch):
    monkeypatch.setenv("OTP_AUTH_ENABLED", "true")
    with _build_auth_client(root_db, secret_key) as c:
        r = c.post("/api/v1/auth/identify", data={"email": sample_user.email})

    assert r.json()["has_otp"] is False


@pytest.mark.cloud_only
def test_cloud_change_password_still_sends_code(client):
    with patch("root.services.account_security.generate_otp", return_value="123456"):
        r = client.post(
            f"{H}/change-password", data={"current_password": PW, "new_password": "brand-new-pass"}
        )

        assert r.status_code == 200, r.text
        assert r.json()["message"].startswith("A verification code")
        assert client.sent[0].called


def _limited():
    return patch("shared.cache.rate_limit_core.RateLimiter.check", return_value=(False, 0, 30))


def test_pending_invitations_empty_in_community(
    community, client, root_db, sample_user, sample_namespace
):
    root_db.add(Invitation(**_invite(sample_user.email)))
    root_db.commit()
    app = FastAPI()
    app.include_router(invitation_admin_router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    r = TestClient(app, headers=client.headers).get("/api/v1/invitations/pending")

    assert (r.status_code, r.json()) == (200, {"data": []})


def test_change_email_to_invited_address_409(
    community, client, root_db, sample_user, sample_namespace
):
    root_db.add(Invitation(**_invite("alice@corp.com")))
    root_db.commit()

    r = client.post(
        f"{H}/change-email", data={"new_email": "alice@corp.com", "current_password": PW}
    )

    assert (r.status_code, r.json()["detail"]) == (409, "email_reserved_by_invitation")
    root_db.refresh(sample_user)
    assert sample_user.email == "test@example.com"


def test_password_confirmed_routes_are_rate_limited_in_community(community, client):
    with _limited():
        pw = client.post(
            f"{H}/change-password", data={"current_password": PW, "new_password": "x" * 10}
        )
        em = client.post(
            f"{H}/change-email", data={"new_email": "n@example.com", "current_password": PW}
        )
        de = client.request("DELETE", H, data={"password": PW})

    assert (pw.status_code, em.status_code, de.status_code) == (429, 429, 429)


def test_change_password_passwordless_account_400(community, client, root_db, sample_user):
    sample_user.password = None
    root_db.commit()

    r = client.post(
        f"{H}/change-password", data={"current_password": PW, "new_password": "brand-new-pass"}
    )

    assert r.status_code == 400
    assert "does not have a local password" in r.json()["detail"]


def test_change_email_reservation_ignores_invited_case(
    community, client, root_db, sample_user, sample_namespace
):
    root_db.add(Invitation(**_invite("Alice@Corp.COM")))
    root_db.commit()

    r = client.post(
        f"{H}/change-email", data={"new_email": "alice@corp.com", "current_password": PW}
    )

    assert (r.status_code, r.json()["detail"]) == (409, "email_reserved_by_invitation")
