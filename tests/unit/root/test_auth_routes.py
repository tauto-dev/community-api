import os
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from root.dependencies import get_root_db
from root.routes.v1.auth import router as auth_router
from root.routes.v1.auth_session import router as auth_session_router
from shared.cache.rate_limit_deps import rate_limit_api, rate_limit_login
from shared.models.User import User
from shared.security.auth import configure_auth, get_root_db_session

pytestmark = pytest.mark.unit


def _build_auth_client(root_db, secret_key):
    configure_auth(secret_key, "test-internal-secret")

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key=secret_key)
    app.state.secret_key = secret_key
    app.include_router(auth_router)
    app.include_router(auth_session_router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    app.dependency_overrides[rate_limit_api] = lambda: True
    app.dependency_overrides[rate_limit_login] = lambda: True
    return TestClient(app)


@pytest.fixture
def auth_client(root_db, secret_key):
    with (
        patch.dict(os.environ, {"OTP_AUTH_ENABLED": "false"}, clear=False),
        patch("root.routes.v1.auth.NamespaceCache.invalidate_user"),
        patch(
            "root.routes.v1.auth.raw_bcrypt.hashpw",
            side_effect=lambda pw, salt: f"hashed::{pw.decode('utf-8')}".encode(),
        ),
        _build_auth_client(root_db, secret_key) as client,
    ):
        yield client


def test_identify_email_returns_available_methods(auth_client, sample_user):
    response = auth_client.post(
        "/api/v1/auth/identify",
        data={"email": sample_user.email},
    )

    assert response.status_code == 200
    assert response.json() == {
        "exists": True,
        "has_password": True,
        "has_otp": False,
        "has_oauth": False,
    }


def test_login_returns_token_for_valid_credentials(auth_client, sample_user):
    response = auth_client.post(
        "/api/v1/auth/login",
        data={"email": sample_user.email, "password": "testpassword123"},
    )

    payload = response.json()
    assert response.status_code == 200
    assert payload["username"] == sample_user.name
    assert isinstance(payload["data"], str) and payload["data"]
    assert isinstance(payload["exp"], int)


def test_login_rejects_invalid_password(auth_client, sample_user):
    response = auth_client.post(
        "/api/v1/auth/login",
        data={"email": sample_user.email, "password": "wrong-password"},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid credentials"


def test_login_rejects_missing_user(auth_client):
    response = auth_client.post(
        "/api/v1/auth/login",
        data={"email": "missing@example.com", "password": "testpassword123"},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid credentials"


@pytest.mark.cloud_only
def test_register_creates_user(auth_client, root_db):
    response = auth_client.post(
        "/api/v1/auth/register",
        data={
            "email": "new@example.com",
            "password": "strongpassword123",
            "name": "newuser",
        },
    )

    created_user = root_db.query(User).filter_by(email="new@example.com").first()

    assert response.status_code == 201
    assert response.json() == {
        "message": "User created successfully",
        "verification_required": True,
    }
    assert created_user is not None
    assert created_user.name == "newuser"
    assert created_user.password != "strongpassword123"


@pytest.mark.cloud_only
def test_register_records_terms_acceptance(auth_client, root_db):
    response = auth_client.post(
        "/api/v1/auth/register",
        data={
            "email": "terms@example.com",
            "password": "strongpassword123",
            "name": "termsuser",
            "terms_version": "2026-10-10",
        },
    )

    user = root_db.query(User).filter_by(email="terms@example.com").first()

    assert response.status_code == 201
    assert user.terms_version == "2026-10-10"
    assert user.terms_accepted_at is not None


def test_register_rejects_duplicate_email(auth_client, sample_user):
    response = auth_client.post(
        "/api/v1/auth/register",
        data={
            "email": sample_user.email,
            "password": "anotherstrongpassword123",
            "name": "another-user",
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Email already exists"


def test_logout_clears_session_for_valid_token(auth_client, sample_user):
    login_response = auth_client.post(
        "/api/v1/auth/login",
        data={"email": sample_user.email, "password": "testpassword123"},
    )
    token = login_response.json()["data"]

    logout_response = auth_client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {token}"},
    )
    refresh_response = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert logout_response.status_code == 200
    assert logout_response.json() == {"message": "Logged out successfully", "idp_logout_url": None}
    assert refresh_response.status_code == 401
    assert refresh_response.json()["detail"] == "Token has been revoked"


def test_refresh_returns_new_token_for_authenticated_session(auth_client, sample_user):
    login_response = auth_client.post(
        "/api/v1/auth/login",
        data={"email": sample_user.email, "password": "testpassword123"},
    )
    original_token = login_response.json()["data"]

    refresh_response = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"Authorization": f"Bearer {original_token}"},
    )

    payload = refresh_response.json()
    assert refresh_response.status_code == 200
    assert payload["username"] == sample_user.name
    assert payload["data"] != original_token
    assert isinstance(payload["exp"], int)


def _login(auth_client, sample_user):
    return auth_client.post(
        "/api/v1/auth/login",
        data={"email": sample_user.email, "password": "testpassword123"},
    ).json()["data"]


def test_refresh_carries_the_original_sign_in_time(auth_client, sample_user, secret_key):
    import jwt as pyjwt

    original = _login(auth_client, sample_user)

    refreshed = auth_client.post(
        "/api/v1/auth/refresh", headers={"Authorization": f"Bearer {original}"}
    ).json()["data"]

    decode = lambda t: pyjwt.decode(t, secret_key, algorithms=["HS256"])  # noqa: E731
    assert decode(refreshed)["sat"] == decode(original)["sat"]


def test_refresh_past_the_absolute_session_limit_is_refused(auth_client, sample_user):
    original = _login(auth_client, sample_user)

    with patch("root.routes.v1.auth_session.session_max_age_seconds", return_value=-1):
        resp = auth_client.post(
            "/api/v1/auth/refresh", headers={"Authorization": f"Bearer {original}"}
        )

    assert resp.status_code == 401


def test_refresh_revokes_the_replaced_token_after_a_grace(auth_client, sample_user, secret_key):
    original = _login(auth_client, sample_user)

    with patch("root.routes.v1.auth_session.blacklist_token") as revoke:
        auth_client.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {original}"})

    revoke.assert_called_once_with(original, secret_key, grace_seconds=30)


def test_refresh_needs_a_session_token_carrying_its_sign_in_time(
    auth_client, sample_user, secret_key
):
    """Without one, refresh would start a new session lifetime."""
    import jwt as pyjwt

    _login(auth_client, sample_user)  # session cookie only
    no_token = auth_client.post("/api/v1/auth/refresh")
    api_token = auth_client.post(
        "/api/v1/auth/refresh", headers={"Authorization": "Bearer tauto_abc"}
    )
    legacy = pyjwt.encode(
        {"id": sample_user.id, "jti": "x", "tv": 0, "exp": 9999999999}, secret_key, "HS256"
    )
    without_sat = auth_client.post(
        "/api/v1/auth/refresh", headers={"Authorization": f"Bearer {legacy}"}
    )

    assert no_token.status_code == 401
    assert api_token.status_code == 401
    assert without_sat.status_code == 401
