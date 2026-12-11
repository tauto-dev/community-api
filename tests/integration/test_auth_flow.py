from unittest.mock import patch
from uuid import uuid4

import pytest


@pytest.mark.integration
# Community root provisions its built-in workspace through the tenant API at startup, which
# this root-only client does not run; community sign-up is covered by the unit suite.
@pytest.mark.cloud_only
def test_auth_flow_register_login_access_and_logout(root_client):
    suffix = uuid4().hex[:8]
    email = f"integration-{suffix}@example.com"
    password = "strongpassword123"
    name = f"integration{suffix}"

    sent: list[str] = []
    with patch(
        "root.services.email_verification.send_otp_verify_email",
        side_effect=lambda *, to, code: sent.append(code) or True,
    ):
        register_response = root_client.post(
            "/api/v1/auth/register",
            data={"email": email, "password": password, "name": name},
        )

    assert register_response.status_code == 201
    assert register_response.json() == {
        "message": "User created successfully",
        "verification_required": True,
    }

    # The email is unconfirmed: the right password is refused until the code is entered.
    blocked = root_client.post("/api/v1/auth/login", data={"email": email, "password": password})
    assert blocked.status_code == 403
    assert blocked.json()["error"] == "email_not_verified"

    verify_response = root_client.post(
        "/api/v1/auth/register/verify", data={"email": email, "code": sent[0]}
    )
    assert verify_response.status_code == 200

    login_response = root_client.post(
        "/api/v1/auth/login",
        data={"email": email, "password": password},
    )

    assert login_response.status_code == 200
    login_payload = login_response.json()
    token = login_payload["data"]
    assert login_payload["username"] == name
    assert isinstance(token, str) and token
    assert isinstance(login_payload["exp"], int)

    auth_headers = {"Authorization": f"Bearer {token}"}
    me_response = root_client.get("/api/v1/users/me", headers=auth_headers)

    assert me_response.status_code == 200
    me_payload = me_response.json()["data"]
    assert me_payload == {
        "id": me_payload["id"],
        "name": name,
        "email": email,
        "namespaces": [],
        "has_local_password": True,
        "ui_preferences": {},
    }

    logout_response = root_client.post("/api/v1/auth/logout", headers=auth_headers)
    assert logout_response.status_code == 200
    # Subset, not equality: the payload also carries `idp_logout_url` (null
    # outside SSO), and pinning the whole dict breaks on every additive change.
    assert logout_response.json()["message"] == "Logged out successfully"

    refresh_response = root_client.post("/api/v1/auth/refresh", headers=auth_headers)
    assert refresh_response.status_code == 401
    assert refresh_response.json()["message"] == "Token has been revoked"
