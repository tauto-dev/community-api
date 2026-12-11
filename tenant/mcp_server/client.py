"""In-process calls from MCP tools to the Tenant REST API.

Tools never touch the database: each one replays the caller's bearer token
against the matching REST route, so authentication, RBAC, the billing gate
and request logging are exactly what a direct API call gets.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError
from starlette.types import ASGIApp

_app: ASGIApp | None = None


def bind_app(app: ASGIApp) -> None:
    """Set the Tenant app that tool calls are dispatched to."""
    global _app
    _app = app


def path(template: str, *names: str) -> str:
    """Fill ``{}`` placeholders with URL-quoted path segments."""
    return template.format(*(quote(name, safe="") for name in names))


async def call_api(
    method: str,
    url: str,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call a Tenant route as the MCP caller; raise ToolError on HTTP errors."""
    token = get_access_token()
    if token is None or _app is None:
        raise ToolError("Not authenticated")
    headers = {
        "Authorization": f"Bearer {token.token}",
        "X-Namespace": (token.claims or {}).get("namespace", ""),
    }
    query = {k: v for k, v in (params or {}).items() if v is not None}
    transport = httpx.ASGITransport(app=_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://tenant") as client:
        response = await client.request(method, url, params=query, headers=headers, json=json_body)

    body = response.json() if response.content else {}
    if response.status_code >= 400:
        detail = body.get("message") or body.get("detail") or body.get("error") or response.text
        raise ToolError(f"{response.status_code}: {detail}")
    return body
