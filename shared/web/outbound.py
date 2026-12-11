"""Guards for server-side requests to URLs a tenant configured.

A namespace admin sets their IdP's issuer URL, and the IdP's discovery document
then names the token, userinfo and admin endpoints the API calls. Without a
guard, any of those can point the API at Postgres, Redis, internal services or
cloud metadata (169.254.169.254) and read the answers back.

Outside development every such request must go to a host that resolves only to
globally routable addresses. Development is exempt: the bundled Keycloak and
kind cluster run on localhost.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException, status

from shared.env import is_development

_CLUSTER_SUFFIXES = (".svc", ".svc.cluster.local", ".cluster.local", ".internal", ".local")


class UnsafeTarget(ValueError):
    """The URL would reach a private, internal or otherwise non-public address."""


def private_targets_allowed() -> bool:
    return is_development()


def tls_verify() -> bool:
    """Whether to verify TLS. ``FLASK_DEBUG`` may turn it off in development only."""
    return not (private_targets_allowed() and os.getenv("FLASK_DEBUG", "").lower() in ("true", "1"))


def check_public_url(url: str) -> None:
    """Raise ``UnsafeTarget`` unless *url* is http(s) to a public host."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").rstrip(".").lower()
    if parsed.scheme not in ("http", "https") or not host:
        raise UnsafeTarget("must be an http(s) URL")
    if parsed.username or parsed.password:
        raise UnsafeTarget("must not contain credentials")
    if private_targets_allowed():
        return
    if host == "localhost" or "." not in host or host.endswith(_CLUSTER_SUFFIXES):
        raise UnsafeTarget("must be a public host")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, ValueError):
        raise UnsafeTarget("cannot be resolved") from None
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise UnsafeTarget("resolves to a non-public address")


def assert_public_url(url: str, field: str) -> str:
    """``check_public_url`` for request input: 400 with the reason."""
    try:
        check_public_url(url)
    except UnsafeTarget as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"{field} {exc}"
        ) from exc
    return url


def _checked_address(host: str, port: int) -> str:
    """Resolve *host* once, refuse any non-public answer, return the address to dial."""
    if private_targets_allowed():
        return host
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, ValueError):
        raise UnsafeTarget(f"{host} cannot be resolved") from None
    addresses = [str(info[4][0]) for info in infos]
    if not addresses or not all(ipaddress.ip_address(a).is_global for a in addresses):
        raise UnsafeTarget(f"{host} resolves to a non-public address")
    return addresses[0]


class _PinnedBackend:
    """Network backend that connects to the address it just checked.

    Checking a URL and then letting the HTTP client resolve it again leaves a
    window where a DNS answer can change to an internal address (rebinding).
    Here the check and the connection use the same resolution. TLS still
    verifies the certificate for the hostname: the connection pool passes it
    to ``start_tls`` separately from the address dialled.
    """

    def __init__(self, inner):
        self._inner = inner

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        address = await asyncio.to_thread(_checked_address, host, port)
        return await self._inner.connect_tcp(
            address,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(self, *_args, **_kwargs):
        raise UnsafeTarget("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def public_transport(*, verify: bool | None = None, module=httpx):
    """An async transport whose every connection, redirects included, may only
    reach public addresses. ``module`` is httpx, or httpx2 for authlib's client.

    Pass it as ``transport=``; the client's own ``verify`` is then ignored, so
    TLS verification is set here.
    """
    transport = module.AsyncHTTPTransport(verify=tls_verify() if verify is None else verify)
    # httpcore keeps the backend on the pool; the attribute is checked by
    # tests/unit/shared/test_outbound.py so an upgrade can't silently drop it.
    transport._pool._network_backend = _PinnedBackend(transport._pool._network_backend)
    return transport
