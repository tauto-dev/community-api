"""CSRFMiddleware — mutating requests must carry a valid CSRF token.

Regression: the middleware existed but no app ever installed it, so every
mutating route accepted requests with no CSRF token at all.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.security.csrf import CSRFMiddleware, _generate_csrf_token

pytestmark = pytest.mark.unit


def _app(exempt_paths: list[str] | None = None) -> TestClient:
    app = FastAPI()
    app.add_middleware(CSRFMiddleware, exempt_paths=exempt_paths or [])

    @app.get("/read")
    def read():
        return {"ok": True}

    @app.post("/mutate")
    def mutate():
        return {"ok": True}

    @app.post("/webhook")
    def webhook():
        return {"ok": True}

    return TestClient(app)


def test_post_without_token_rejected():
    resp = _app().post("/mutate")
    assert resp.status_code == 400
    assert "csrf" in resp.json()["error"].lower()


def test_post_with_valid_token_passes():
    token = _generate_csrf_token()
    resp = _app().post("/mutate", headers={"X-CSRFToken": token})
    assert resp.status_code == 200


def test_post_with_second_header_name_passes():
    token = _generate_csrf_token()
    resp = _app().post("/mutate", headers={"X-CSRF-Token": token})
    assert resp.status_code == 200


def test_exempt_path_passes_without_token():
    resp = _app(exempt_paths=["/webhook"]).post("/webhook")
    assert resp.status_code == 200


def test_get_never_blocked():
    resp = _app().get("/read")
    assert resp.status_code == 200


def test_tampered_token_rejected():
    token = _generate_csrf_token()
    tampered = token[:-1] + ("a" if token[-1] != "a" else "b")
    resp = _app().post("/mutate", headers={"X-CSRFToken": tampered})
    assert resp.status_code == 400


def test_expired_token_rejected(monkeypatch):
    import shared.security.csrf as csrf_mod

    monkeypatch.setattr(csrf_mod, "CSRF_TOKEN_LIFETIME", -1)
    token = _generate_csrf_token()
    resp = _app().post("/mutate", headers={"X-CSRFToken": token})
    assert resp.status_code == 400


# Header credentials cannot be forged cross-site, so they skip the token check.


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer eyJhbGciOi.jwt.value"},
        {"Authorization": "bearer tauto_apitoken"},
        {"X-API-Token": "tauto_apitoken"},
    ],
)
def test_header_credential_passes_without_token(headers):
    resp = _app().post("/mutate", headers=headers)
    assert resp.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer "},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"X-API-Token": "  "},
        {"Cookie": "session=abc"},
    ],
)
def test_cookie_or_empty_credential_still_needs_token(headers):
    resp = _app().post("/mutate", headers=headers)
    assert resp.status_code == 400


@pytest.mark.parametrize(
    ("path", "exempt"),
    [
        ("/api/v1/auth/login", True),
        ("/api/v1/auth/login/", True),
        ("/api/v1/auth/register/verify", True),
        ("/api/v1/auth/otp/send", True),
        ("/api/v1/auth/loginx", False),
        ("/api/v1/auth/login-other", False),
        ("/api/v1/auth/password-reset-link", False),
        ("/api/v1/auth", False),
    ],
)
def test_exemptions_match_whole_segments(path, exempt):
    from shared.security.csrf import is_exempt_path

    exempt_paths = ["/api/v1/auth/login", "/api/v1/auth/register", "/api/v1/auth/otp/"]
    assert is_exempt_path(path, exempt_paths) is exempt
