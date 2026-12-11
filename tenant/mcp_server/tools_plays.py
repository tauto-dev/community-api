"""MCP tools for plays (Ansible playbooks): list, inspect, run."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from tenant.mcp_server.client import call_api, path

READ_ONLY = ToolAnnotations(read_only_hint=True)


def register(mcp: MCPServer) -> None:
    @mcp.tool(annotations=READ_ONLY)
    async def list_plays(
        search: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        """List plays (Ansible playbooks), newest first."""
        params = {"search": search, "page": page, "page_size": page_size}
        return await call_api("GET", "/api/v1/plays", params)

    @mcp.tool(annotations=READ_ONLY)
    async def get_play(name: str) -> dict[str, Any]:
        """Get a play's details: project, playbook path, inventory, variables, runner."""
        return await call_api("GET", path("/api/v1/plays/{}", name))

    @mcp.tool(annotations=ToolAnnotations(destructive_hint=True, open_world_hint=True))
    async def run_play(
        name: str,
        extra_vars: str = "",
        limit: str | None = None,
        tags: str | None = None,
        check_mode: bool | None = None,
    ) -> dict[str, Any]:
        """Start a run of a play. This executes the playbook against real hosts.

        Optional launch-time overrides: ``extra_vars`` (YAML mapping, wins over
        the play's variables), ``limit`` (host names, addresses or groups,
        comma-separated), ``tags``, and ``check_mode`` (dry run). Omitted ones
        keep the play's saved values; a play can lock some of them, and a
        launch that changes a locked one is refused.
        Returns the new run's name; follow it with get_run and get_run_logs.
        """
        overrides = {
            k: v
            for k, v in {
                "extra_vars": extra_vars,
                "limit": limit,
                "tags": tags,
                "check_mode": check_mode,
            }.items()
            if v not in (None, "")
        }
        return await call_api(
            "POST", path("/api/v1/plays/{}/run", name), json_body=overrides or None
        )
