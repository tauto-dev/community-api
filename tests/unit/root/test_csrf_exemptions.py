"""Root app CSRF exemptions — pre-auth routes the front calls with raw fetch().

Regression: email-code (OTP) login failed with "CSRF validation failed" because
/api/v1/auth/otp/* was missing from the exempt list, while the front's server
actions call it without a CSRF token, like /auth/login.
"""

from __future__ import annotations

import pytest

from root.app import create_app
from root.routes.v1.mcp_oauth import MCP_OAUTH_PATHS
from shared.security.csrf import CSRFMiddleware

pytestmark = pytest.mark.unit


def _exempt_paths() -> list[str]:
    app = create_app()
    mw = next(m for m in app.user_middleware if m.cls is CSRFMiddleware)
    return mw.kwargs["exempt_paths"]


@pytest.mark.parametrize("path", ["/api/v1/auth/otp/send", "/api/v1/auth/otp/verify"])
def test_otp_login_is_csrf_exempt(path):
    assert any(path.startswith(p) for p in _exempt_paths())


# Every mutating route that skips CSRF, reviewed one by one. A new route that lands
# under an exempt prefix fails here until someone confirms it authenticates itself
# (pre-auth form, single-use token, signature, PKCE) and adds it.
REVIEWED = {
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/register/verify"),
    ("POST", "/api/v1/auth/register/resend"),
    ("POST", "/api/v1/auth/identify"),
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/refresh"),
    ("POST", "/api/v1/auth/otp/send"),
    ("POST", "/api/v1/auth/otp/verify"),
    ("POST", "/api/v1/auth/password-reset"),
    ("POST", "/api/v1/invitations/preview"),
    ("DELETE", "/internal/v1/community/users/{user_id}"),
}


def test_exempt_mutating_routes_are_the_reviewed_ones():
    from shared.security.csrf import is_exempt_path

    app = create_app()
    exempt = _exempt_paths()
    found = {
        (method.upper(), path)
        for path, item in app.openapi()["paths"].items()
        for method in item
        if method.upper() not in {"GET", "HEAD", "OPTIONS"} and is_exempt_path(path, exempt)
    }
    assert ("POST", "/api/v1/auth/login") in found
    unreviewed = {
        (m, p)
        for m, p in found
        if (m, p) not in REVIEWED and not p.startswith(("/api/v1/auth/oauth/", *MCP_OAUTH_PATHS))
    }
    assert not unreviewed


def test_a_lookalike_path_is_not_exempt():
    from shared.security.csrf import is_exempt_path

    assert not is_exempt_path("/api/v1/auth/password-reset-link", _exempt_paths())
    assert not is_exempt_path("/api/v1/auth/loginx", _exempt_paths())
