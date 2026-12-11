"""Client side of service-to-service calls (the counterpart to ``InternalAuth``).

Root, tenant and billing never import each other's packages — they call each
other over HTTP with a shared secret. That rule left five near-identical blocks
of ``httpx`` + header + base-URL plumbing scattered across three apps, and with
them five chances to get the failure mode wrong. One of those five *was* wrong:
an unset ``BILLING_API_URL`` was read as "billing has nothing to say", which the
namespace reaper then took as "this namespace is closed" and scheduled for
deletion — with its Stripe subscription still live.

So the rule lives here, once: **a peer URL that is not configured is a
misconfiguration, never an answer.** Every call returns ``None`` for it, exactly
as it does for a timeout, and callers decide what "no answer" means for them.
None of them may treat it as success.
"""

from __future__ import annotations

import os

import httpx

from shared.env import internal_shared_secret
from shared.observability.logging import get_logger

logger = get_logger(__name__)


class ServiceUrlMissing(RuntimeError):
    """A peer service URL is required for this deployment but is not set."""


def service_url(env_var: str) -> str | None:
    """The configured base URL for a peer service, or ``None``.

    Treats empty and unset identically — an empty value in an env file is a
    misconfiguration, not a deliberate opt-out.
    """
    return (os.getenv(env_var) or "").strip().rstrip("/") or None


# The secret is the *callee's*: each service checks its own inbound
# INTERNAL_SHARED_SECRET and is given only the secrets of the peers it calls
# (root -> tenant, billing; tenant -> billing; admin -> billing). A secret
# leaked from one service opens only what that service could already reach.
_PEER_SECRET = {
    "ROOT_API_URL": "ROOT_INTERNAL_SECRET",
    "TENANT_API_URL": "TENANT_INTERNAL_SECRET",
    "BILLING_API_URL": "BILLING_INTERNAL_SECRET",
}


def _headers(env_var: str) -> dict[str, str]:
    # Unset (development): every service shares INTERNAL_SHARED_SECRET.
    secret = os.getenv(_PEER_SECRET.get(env_var, ""), "") or internal_shared_secret()
    return {"X-Internal-Secret": secret}


def internal_call(
    method: str, env_var: str, path: str, *, timeout: float
) -> tuple[int | None, dict | None]:
    """Call a peer service and keep its status code.

    ``(None, None)`` means no answer at all (URL missing, unreachable, timeout),
    which callers must not confuse with an answer such as a 404 or 409.
    """
    base_url = service_url(env_var)
    if base_url is None:
        logger.error("internal_client.url_missing", env_var=env_var, path=path)
        return None, None

    try:
        response = httpx.request(
            method, f"{base_url}{path}", headers=_headers(env_var), timeout=timeout
        )
    except Exception as exc:
        logger.warning(
            "internal_client.request_failed",
            env_var=env_var,
            path=path,
            method=method,
            error=str(exc),
        )
        return None, None
    try:
        body = response.json()
    except ValueError:
        body = None
    return response.status_code, body if isinstance(body, dict) else None


def _request(method: str, env_var: str, path: str, *, timeout: float) -> dict | None:
    """Call a peer service. ``None`` means "no answer" — never "nothing to do".

    Logs a missing URL at ERROR (an operator has to fix it) and a failed call at
    WARNING (it may well succeed on the next attempt).
    """
    status_code, body = internal_call(method, env_var, path, timeout=timeout)
    if status_code is None:
        return None
    if status_code >= 400:
        logger.warning(
            "internal_client.request_failed",
            env_var=env_var,
            path=path,
            method=method,
            error=f"HTTP {status_code}",
        )
        return None
    return body


def internal_get(env_var: str, path: str, *, timeout: float = 3.0) -> dict | None:
    """GET a peer service. Short default timeout — GETs sit in request paths."""
    return _request("GET", env_var, path, timeout=timeout)


def internal_post(env_var: str, path: str, *, timeout: float = 10.0) -> dict | None:
    """POST to a peer service. Longer default timeout — POSTs do work."""
    return _request("POST", env_var, path, timeout=timeout)
