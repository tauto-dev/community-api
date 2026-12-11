"""
Shared HTTP utilities for API routes.

Provides helpers used by both Root and Tenant APIs for building
external URLs, sanitising redirect targets, and extracting client IPs.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from fastapi import Request


def frontend_url(request: Request | None = None) -> str:
    """Public origin of the customer app (``FRONTEND_URL``), no trailing slash.

    The single place that owns the variable and its local-dev default; every
    redirect and email link back to the app goes through it. With a request,
    the app's ``state.frontend_url`` wins when set (both apps set it at
    startup; tests override it there).
    """
    state_url = getattr(request.app.state, "frontend_url", None) if request else None
    url: str = state_url or os.environ.get("FRONTEND_URL") or "http://localhost:3000"
    return url.rstrip("/")


def get_external_origin(
    request: Request,
    env_var: str = "EXTERNAL_URL",
) -> str:
    """Best-effort public origin for building absolute URLs.

    Checks the env var named by *env_var* first (recommended in dev and
    production), then falls back to request headers.

    Args:
        request: The incoming Starlette/FastAPI request.
        env_var:  Name of the environment variable that holds the explicit
                  origin (e.g. ``EXTERNAL_URL`` for root, ``TENANT_EXTERNAL_URL``
                  for tenant).
    """
    # Explicit override — always wins
    env_url = os.environ.get(env_var, "").strip().rstrip("/")
    if env_url:
        return env_url

    def _first(name: str) -> str:
        value = request.headers.get(name, "").strip()
        return value.split(",", 1)[0].strip() if value else ""

    proto = _first("X-Forwarded-Proto") or request.url.scheme

    host = ""
    if _first("X-TAUTO-FRONT"):
        host = _first("X-Forwarded-Host")
    if not host:
        host = _first("Host") or request.url.netloc

    return f"{proto}://{host}"


def sanitize_next(next_value: str | None) -> str:
    """Prevent open-redirects — only allow same-site relative paths."""
    if not next_value:
        return "/"

    next_value = next_value.strip()
    if not next_value:
        return "/"

    # Browsers read "\" as "/" and drop tabs and newlines, so "/\evil.com"
    # or "/\<tab>/evil.com" would become "//evil.com", another site.
    if "\\" in next_value or any(ord(c) < 0x20 or c == "\x7f" for c in next_value):
        return "/"

    parsed = urlparse(next_value)
    if parsed.scheme or parsed.netloc or next_value.startswith("//"):
        return "/"

    if not next_value.startswith("/"):
        return "/"

    return next_value


def get_client_ip(request: Request) -> str:
    """The client IP for rate limiting and logs.

    Never read X-Forwarded-For here: its leftmost value is whatever the client
    sent. uvicorn already resolved the real address into ``request.client``,
    trusting the header only from peers in ``FORWARDED_ALLOW_IPS`` and walking
    it from the right past those trusted proxies.
    """
    return request.client.host if request.client else "unknown"
