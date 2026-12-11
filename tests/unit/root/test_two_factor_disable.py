"""Disabling 2FA ends every other session; the current one gets a new token."""

from unittest.mock import patch

import pyotp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.routes.v1.two_factor import router as status_router
from root.routes.v1.two_factor_setup import router
from shared.models.UserTOTP import UserTOTP
from shared.security.auth import configure_auth, get_root_db_session

pytestmark = pytest.mark.unit


@pytest.fixture
def client(root_db, sample_user, secret_key):
    configure_auth(secret_key, "test-internal-secret")
    secret = pyotp.random_base32()
    totp = UserTOTP(user_id=sample_user.id, _secret_encrypted="", enabled=True)
    totp.secret = secret
    root_db.add(totp)
    root_db.commit()
    app = FastAPI()
    app.include_router(router)
    app.include_router(status_router)
    app.state.secret_key = secret_key
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    with patch("shared.security.jwt.is_token_blacklisted", return_value=False):
        yield TestClient(app), secret


def _me(test_client, token):
    # Any CurrentUser route checks the token version; status is the cheapest.
    return test_client.get(
        "/api/v1/users/me/2fa/status", headers={"Authorization": f"Bearer {token}"}
    )


def test_disable_bumps_the_version_and_hands_this_session_a_new_token(
    client, make_token, sample_user, root_db
):
    test_client, secret = client
    old = make_token(sample_user.id, sample_user.token_version or 0)

    response = test_client.post(
        "/api/v1/users/me/2fa/disable",
        data={"code": pyotp.TOTP(secret).now()},
        headers={"Authorization": f"Bearer {old}"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token"] and body["username"] == sample_user.name
    assert _me(test_client, old).status_code == 401  # other sessions: ended
    assert _me(test_client, body["token"]).status_code == 200  # this one: carries on
