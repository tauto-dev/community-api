"""MCP endpoint: bearer auth, discovery metadata, and tools proxying to REST."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from tenant.mcp_server.server import mount_mcp

pytestmark = pytest.mark.unit

PROTOCOL = "2025-06-18"
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Authorization": "Bearer tauto_valid",
    "MCP-Protocol-Version": PROTOCOL,
}
GRANT = SimpleNamespace(
    oauth_client_id="client-1", user_id=7, namespace=SimpleNamespace(name="teamone")
)


def _verify(token):
    if token != "tauto_valid":
        raise HTTPException(status_code=401, detail="Invalid API token")
    return GRANT


@pytest.fixture
def client():
    @asynccontextmanager
    async def lifespan(app):
        async with app.state.mcp_session_manager.run():
            yield

    app = FastAPI(lifespan=lifespan)

    # Stand-ins for the REST routes the tools replay against.
    @app.get("/api/v1/plays")
    async def plays(request: Request):
        return {
            "auth": request.headers.get("authorization"),
            "namespace": request.headers.get("x-namespace"),
            "query": dict(request.query_params),
        }

    @app.post("/api/v1/plays/{name}/run")
    async def run(name: str):
        raise HTTPException(status_code=403, detail="API token lacks 'write' permission")

    @app.get("/api/v1/runs/{name}/logs")
    async def logs(name: str):
        return {"logs": "\n".join(f"line {i}" for i in range(10)), "truncated": False}

    mount_mcp(app)
    with (
        patch("tenant.mcp_server.server.load_active_api_token", side_effect=_verify),
        TestClient(app) as test_client,
    ):
        yield test_client


def _rpc(client, method, params=None, headers=HEADERS):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, headers=headers)


def _call(client, name, arguments=None):
    response = _rpc(client, "tools/call", {"name": name, "arguments": arguments or {}})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def test_missing_or_bad_token_gets_401_with_resource_metadata(client):
    for auth in ({}, {"Authorization": "Bearer tauto_revoked"}):
        response = _rpc(client, "tools/list", headers={**HEADERS, **auth} if auth else {})
        assert response.status_code == 401
    assert "oauth-protected-resource/mcp" in response.headers["www-authenticate"]


def test_protected_resource_metadata_points_to_root_issuer(client):
    body = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert body["resource"].endswith("/mcp")
    assert body["authorization_servers"] == ["http://localhost:5000"]


def test_tools_are_listed_with_safety_annotations(client):
    tools = {t["name"]: t for t in _rpc(client, "tools/list").json()["result"]["tools"]}
    assert {"list_plays", "get_play", "run_play", "get_run_logs", "stop_run", "rerun"} <= set(tools)
    assert tools["list_plays"]["annotations"]["readOnlyHint"] is True
    assert tools["run_play"]["annotations"]["destructiveHint"] is True


def test_tool_replays_caller_token_and_namespace(client):
    result = _call(client, "list_plays", {"search": "web"})
    assert result["isError"] is False
    assert result["structuredContent"] == {
        "auth": "Bearer tauto_valid",
        "namespace": "teamone",
        "query": {"search": "web", "page": "1", "page_size": "25"},
    }


def test_rest_error_surfaces_as_tool_error(client):
    result = _call(client, "run_play", {"name": "deploy"})
    assert result["isError"] is True
    assert "403" in result["content"][0]["text"]


def test_run_logs_are_tailed(client):
    result = _call(client, "get_run_logs", {"name": "run-1", "tail_lines": 3})
    assert result["structuredContent"]["logs"] == "line 7\nline 8\nline 9"
    assert result["structuredContent"]["truncated"] is True


def test_real_tenant_app_answers_401_not_csrf_400():
    """Discovery starts with an unauthenticated POST: the CSRF middleware must let it through."""
    from tenant.app import create_app

    response = TestClient(create_app()).post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers=HEADERS | {"Authorization": ""},
    )
    assert response.status_code == 401
    assert "resource_metadata=" in response.headers["www-authenticate"]
