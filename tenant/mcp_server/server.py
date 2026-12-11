"""MCP endpoint of the Tenant API (``/mcp``, Streamable HTTP).

Resource server only: bearer tokens are ``tauto_`` API tokens, either pasted
by the user or issued by the Root API's OAuth flow (the Root API is the
advertised authorization server). Stateless JSON mode keeps no session in
process memory, so any replica can serve any request.
"""

from __future__ import annotations

import asyncio
import os
from typing import cast

from fastapi import FastAPI, HTTPException
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.routing import Route

from tenant.mcp_server import tools_plays, tools_resources, tools_runs
from tenant.mcp_server.client import bind_app
from tenant.utils.auth_api_token import load_active_api_token

MCP_PATH = "/mcp"


def _url(value: str) -> AnyHttpUrl:
    # Passed as a plain string on purpose: AuthSettings validates it itself, and
    # AnyHttpUrl(...) would add a trailing slash that changes the advertised issuer
    # (clients compare it byte for byte). The cast is only for mypy.
    return cast(AnyHttpUrl, value)


INSTRUCTIONS = (
    "Tauto runs Ansible playbooks ('plays') against inventories of hosts. This "
    "connection works in one namespace, with the permissions the user chose when "
    "connecting, capped by their current role there. run_play, stop_run and rerun "
    "act on real infrastructure: confirm with the user first. After run_play, poll "
    "get_run until it finishes, then read get_run_logs. These tools cannot create, "
    "edit or delete resources. When something is denied, tell the user whether "
    "their role or this connection blocks it; for the connection, they can change "
    "it in Tauto → Account → API Tokens → Edit access. Don't retry."
)


class ApiTokenVerifier:
    """Accept active, unexpired ``tauto_`` API tokens (OAuth-issued or pasted)."""

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token.startswith("tauto_"):
            return None
        try:
            api_token = await asyncio.to_thread(load_active_api_token, token)
        except HTTPException:
            return None
        return AccessToken(
            token=token,
            client_id=api_token.oauth_client_id or "api-token",
            scopes=[],
            subject=str(api_token.user_id),
            claims={"namespace": api_token.namespace.name},
        )


def build_mcp_server() -> tuple[MCPServer, Starlette]:
    """Create the MCP server and its Starlette app (routes + bearer auth)."""
    tenant_url = os.getenv("TENANT_EXTERNAL_URL", "http://localhost:5001").rstrip("/")
    mcp = MCPServer(
        name="tauto",
        title="Tauto",
        instructions=INSTRUCTIONS,
        token_verifier=ApiTokenVerifier(),
        auth=AuthSettings(
            issuer_url=_url(os.getenv("ROOT_EXTERNAL_URL", "http://localhost:5000")),
            resource_server_url=_url(f"{tenant_url}{MCP_PATH}"),
            # Tokens are namespace-bound API tokens, not audience-bound JWTs.
            validate_token_resource=False,
        ),
    )
    for module in (tools_plays, tools_runs, tools_resources):
        module.register(mcp)

    starlette_app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        # DNS-rebinding protection guards unauthenticated local servers; this
        # endpoint is remote and every request must carry a bearer token.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return mcp, starlette_app


def mount_mcp(app: FastAPI) -> None:
    """Serve the MCP routes from *app*; its lifespan runs the session manager.

    Each route targets the MCP Starlette app as a whole so its bearer-auth
    middleware runs, while every other path keeps the Tenant API's handlers.
    """
    mcp, mcp_app = build_mcp_server()
    for route in mcp_app.routes:
        if isinstance(route, Route):
            app.router.routes.append(Route(route.path, endpoint=mcp_app))
    app.state.mcp_session_manager = mcp.session_manager
    bind_app(app)
