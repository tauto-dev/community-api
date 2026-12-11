"""Read-only MCP tools for projects, inventories, and hosts."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from tenant.mcp_server.client import call_api, path

READ_ONLY = ToolAnnotations(read_only_hint=True)


def register(mcp: MCPServer) -> None:
    @mcp.tool(annotations=READ_ONLY)
    async def list_projects(
        search: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        """List projects (git repositories holding playbooks)."""
        params = {"search": search, "page": page, "page_size": page_size}
        return await call_api("GET", "/api/v1/projects", params)

    @mcp.tool(annotations=READ_ONLY)
    async def get_project(name: str) -> dict[str, Any]:
        """Get a project's details, including its repository and playbooks."""
        return await call_api("GET", path("/api/v1/projects/{}", name))

    @mcp.tool(annotations=READ_ONLY)
    async def list_inventories(
        search: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        """List inventories (groups of hosts plays run against)."""
        params = {"search": search, "page": page, "page_size": page_size}
        return await call_api("GET", "/api/v1/inventories", params)

    @mcp.tool(annotations=READ_ONLY)
    async def get_inventory(name: str) -> dict[str, Any]:
        """Get an inventory's details and its hosts."""
        return await call_api("GET", path("/api/v1/inventories/{}", name))

    @mcp.tool(annotations=READ_ONLY)
    async def list_hosts(
        search: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        """List managed hosts."""
        params = {"search": search, "page": page, "page_size": page_size}
        return await call_api("GET", "/api/v1/hosts", params)

    @mcp.tool(annotations=READ_ONLY)
    async def get_host(name: str) -> dict[str, Any]:
        """Get a host's details."""
        return await call_api("GET", path("/api/v1/hosts/{}", name))
