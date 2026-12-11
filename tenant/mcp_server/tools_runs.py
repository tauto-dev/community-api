"""MCP tools for runs: list, inspect, read logs, stop, rerun."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from tenant.mcp_server.client import call_api, path

READ_ONLY = ToolAnnotations(read_only_hint=True)
CHANGES_RUNS = ToolAnnotations(destructive_hint=True, open_world_hint=True)
MAX_LOG_LINES = 2000


def register(mcp: MCPServer) -> None:
    @mcp.tool(annotations=READ_ONLY)
    async def list_runs(
        search: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        """List runs, most recent first. `search` matches run or play names;
        `status` filters (e.g. running, successful, failed)."""
        params = {"search": search, "status": status, "page": page, "page_size": page_size}
        return await call_api("GET", "/api/v1/runs", params)

    @mcp.tool(annotations=READ_ONLY)
    async def get_run(name: str) -> dict[str, Any]:
        """Get a run's status, timings, play, and result summary."""
        return await call_api("GET", path("/api/v1/runs/{}", name))

    @mcp.tool(annotations=READ_ONLY)
    async def get_run_logs(name: str, tail_lines: int = 200) -> dict[str, Any]:
        """Get the last `tail_lines` lines of a run's Ansible output (max 2000)."""
        body = await call_api("GET", path("/api/v1/runs/{}/logs", name))
        lines = (body.get("logs") or "").splitlines()
        keep = max(1, min(tail_lines, MAX_LOG_LINES))
        body["truncated"] = body.get("truncated", False) or len(lines) > keep
        body["logs"] = "\n".join(lines[-keep:])
        return body

    @mcp.tool(annotations=CHANGES_RUNS)
    async def stop_run(name: str) -> dict[str, Any]:
        """Stop a running run."""
        return await call_api("POST", path("/api/v1/runs/{}/stop", name))

    @mcp.tool(annotations=CHANGES_RUNS)
    async def rerun(name: str) -> dict[str, Any]:
        """Start a new run with the same play and inputs as an earlier run."""
        return await call_api("POST", path("/api/v1/runs/{}/rerun", name))
