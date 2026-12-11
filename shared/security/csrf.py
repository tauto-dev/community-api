"""
CSRF protection utilities for FastAPI.

CSRF abuses credentials the browser attaches on its own, i.e. cookies. A
request that carries its credential in a header (``Authorization: Bearer`` or
``X-API-Token``) cannot be forged cross-site: another origin does not know the
token, and setting either header forces a CORS preflight that production CORS
rejects. Those requests skip the check (OWASP CSRF cheat sheet); everything
else must carry a signed CSRF token. This relies on strict CORS in production
— ``CORS_ALLOW_ORIGINS=*`` with credentials is dev-only.
"""

import hashlib
import hmac
import os
import secrets
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from shared.env import secret_key
from shared.web.schemas import CsrfTokenResponse

# CSRF configuration
CSRF_TOKEN_LIFETIME = int(os.getenv("WTF_CSRF_TIME_LIMIT", "3600"))  # 1 hour
CSRF_HEADER_NAMES = ["X-CSRFToken", "X-CSRF-Token"]


router = APIRouter(prefix="/api", tags=["csrf"])


def _generate_csrf_token() -> str:
    """Generate a signed CSRF token."""
    timestamp = str(int(datetime.now().timestamp()))
    random_part = secrets.token_urlsafe(32)

    # Create signature
    message = f"{timestamp}:{random_part}"
    signature = hmac.new(secret_key().encode(), message.encode(), hashlib.sha256).hexdigest()[:16]

    return f"{timestamp}:{random_part}:{signature}"


def _has_header_credential(request: Request) -> bool:
    """True when the request authenticates itself with a header, not a cookie.

    Only presence is checked: a bogus value fails authentication downstream,
    and the session cookie alone never authorizes a write.
    """
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return True
    return bool(request.headers.get("X-API-Token", "").strip())


def is_exempt_path(path: str, exempt_paths: list[str]) -> bool:
    """True for an exempt path itself or anything below it, segment by segment.

    ``/api/v1/auth/password-reset`` exempts ``/api/v1/auth/password-reset/x`` but
    not ``/api/v1/auth/password-reset-link``: a plain ``startswith`` would drop
    CSRF protection from any future route that merely shares the spelling.
    """
    return any(path == p.rstrip("/") or path.startswith(p.rstrip("/") + "/") for p in exempt_paths)


def _validate_csrf_token(token: str) -> bool:
    """Validate a CSRF token."""
    try:
        parts = token.split(":")
        if len(parts) != 3:
            return False

        timestamp, random_part, signature = parts

        # Check expiry
        token_time = int(timestamp)
        if datetime.now().timestamp() - token_time > CSRF_TOKEN_LIFETIME:
            return False

        # Verify signature
        message = f"{timestamp}:{random_part}"
        expected_signature = hmac.new(
            secret_key().encode(), message.encode(), hashlib.sha256
        ).hexdigest()[:16]

        return hmac.compare_digest(signature, expected_signature)
    except (ValueError, TypeError):
        return False


@router.get("/csrf-token", response_model=CsrfTokenResponse)
async def get_csrf_token():
    """
    Return a fresh CSRF token for SPA clients.

    The token should be included in the X-CSRFToken header for all
    mutating requests (POST, PUT, PATCH, DELETE).
    """
    token = _generate_csrf_token()
    return {"csrf_token": token}


class CSRFMiddleware:
    """
    CSRF middleware for FastAPI.

    Usage:
        app.add_middleware(CSRFMiddleware, exempt_paths=["/api/auth/login"])
    """

    def __init__(
        self,
        app,
        exempt_paths: list[str] | None = None,
        exempt_methods: set[str] | None = None,
    ):
        self.app = app
        self.exempt_paths = exempt_paths or []
        self.exempt_methods = exempt_methods or {"GET", "HEAD", "OPTIONS"}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        request = Request(scope, receive)

        # Skip exempt methods
        if request.method in self.exempt_methods:
            return await self.app(scope, receive, send)

        # Skip exempt paths
        if is_exempt_path(request.url.path, self.exempt_paths):
            return await self.app(scope, receive, send)

        if _has_header_credential(request):
            return await self.app(scope, receive, send)

        # Check CSRF token
        token = next(
            (request.headers.get(h) for h in CSRF_HEADER_NAMES if request.headers.get(h)), None
        )

        if not token or not _validate_csrf_token(token):
            response = JSONResponse(
                status_code=400,
                content={
                    "error": "CSRF validation failed",
                    "message": "Invalid or missing CSRF token",
                },
            )
            return await response(scope, receive, send)

        return await self.app(scope, receive, send)
