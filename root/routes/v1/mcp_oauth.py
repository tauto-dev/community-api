"""
MCP OAuth: the SDK's authorization-server routes plus the consent screen API.

``build_mcp_auth_routes()`` returns the MCP SDK routes served at the root of
this API (``/.well-known/oauth-authorization-server``, ``/authorize``,
``/token``, ``/register``, ``/revoke``), rate limited per client IP.

``/authorize`` sends the browser to the frontend consent page, which reads and
answers the pending request through the two routes below with the user's
session token.
"""

from __future__ import annotations

import asyncio
import os
from typing import cast
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, status
from mcp.server.auth.routes import create_auth_routes
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from root.schemas.mcp_oauth import (
    McpConsentDecision,
    McpConsentRedirect,
    McpConsentRequestOut,
)
from root.services.api_token_issue import resolve_token_permissions
from root.services.mcp_oauth_provider import (
    McpOAuthProvider,
    complete_request,
    load_pending_request,
)
from shared.cache import rate_limit_core
from shared.observability.logging import get_logger
from shared.security.auth import CurrentUser

logger = get_logger(__name__)


def _url(value: str) -> AnyHttpUrl:
    # Passed as a plain string on purpose: AuthSettings validates it itself, and
    # AnyHttpUrl(...) would add a trailing slash that changes the advertised issuer
    # (clients compare it byte for byte). The cast is only for mypy.
    return cast(AnyHttpUrl, value)


router = APIRouter(prefix="/api/v1/oauth/mcp", tags=["mcp-oauth"])

# Paths served by the SDK; CSRF-exempt in root/app.py (no cookie auth there).
MCP_OAUTH_PATHS = ["/authorize", "/token", "/register", "/revoke"]
_REGISTER_LIMIT, _REGISTER_WINDOW = 20, 3600

_EXPIRED = "This login request has expired. Start the connection again from your MCP client."


def _rate_limited(app: ASGIApp, limit: int, window: int) -> ASGIApp:
    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            ip = rate_limit_core.get_client_ip(Request(scope))
            key = f"mcp_oauth:{scope['path']}:{ip}"
            try:
                allowed, _, retry_after = await asyncio.to_thread(
                    rate_limit_core.RateLimiter().check, key, limit, window
                )
            except Exception:  # noqa: BLE001 — fail closed: these are sign-in endpoints
                logger.exception("mcp_oauth.rate_limiter_error")
                response = JSONResponse(
                    {"error": "temporarily_unavailable", "error_description": "Try again later"},
                    status_code=503,
                )
                return await response(scope, receive, send)
            if not allowed:
                response = JSONResponse(
                    {"error": "temporarily_unavailable", "error_description": "Too many requests"},
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                )
                return await response(scope, receive, send)
        await app(scope, receive, send)

    return wrapped


def build_mcp_auth_routes() -> list[Route]:
    """SDK authorization-server routes, issuer = this API's external URL."""
    settings = AuthSettings(
        issuer_url=_url(os.getenv("EXTERNAL_URL", "http://localhost:5000")),
        resource_server_url=None,
    )
    routes = create_auth_routes(
        provider=McpOAuthProvider(),
        issuer_url=settings.issuer_url,
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=True),
    )
    for route in routes:
        if route.path == "/register":
            route.app = _rate_limited(route.app, _REGISTER_LIMIT, _REGISTER_WINDOW)
        else:
            route.app = _rate_limited(
                route.app, rate_limit_core.DEFAULT_API_LIMIT, rate_limit_core.DEFAULT_API_WINDOW
            )
    return routes


# Sync on purpose: blocking Redis/DB work runs in FastAPI's threadpool and the
# handlers only touch the user's eager-loaded namespaces (see routes/v1/tokens.py).
@router.get("/requests/{request_id}", response_model=McpConsentRequestOut)
def get_consent_request(request_id: str, user: CurrentUser):
    """Describe a pending MCP client login.

    The page picks the namespace and permissions with the API token pickers
    (``/api/v1/tokens/namespaces`` and ``/api/v1/tokens/permissions``).
    """
    _ = user
    pending = load_pending_request(request_id)
    if not pending:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_EXPIRED)
    return {
        "client_name": pending["client_name"],
        "redirect_host": urlparse(pending["redirect_uri"]).netloc,
    }


@router.post("/requests/{request_id}", response_model=McpConsentRedirect)
def decide_consent_request(request_id: str, decision: McpConsentDecision, user: CurrentUser):
    """Approve (one namespace + permissions) or deny a pending MCP login.

    Permissions are capped by the user's role there, like an API token, and
    checked again against their current role on every call.
    """
    if not decision.approve:
        redirect_url = complete_request(request_id)
    else:
        namespace = next((ns for ns in user.namespaces if ns.id == decision.namespace_id), None)
        if namespace is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have access to this namespace",
            )
        try:
            permissions = resolve_token_permissions(user, namespace, decision.permissions)
        except PermissionError as e:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e)) from e
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
        redirect_url = complete_request(
            request_id, user_id=user.id, namespace_id=namespace.id, permissions=permissions
        )

    if redirect_url is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_EXPIRED)
    logger.info("mcp_oauth.consent_decided", user=user.name, approved=decision.approve)
    return {"redirect_url": redirect_url}
