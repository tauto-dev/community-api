"""API-token auth: effective permission = token grant ∩ the user's current role."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from shared.models.APIToken import APIToken
from tenant.utils.auth_api_token import get_namespace_context_api_token

pytestmark = pytest.mark.unit

NAMESPACE = "teamone"


def _request(method: str, path: str) -> Request:
    return Request(
        {"type": "http", "method": method, "path": path, "headers": [], "query_string": b""}
    )


NS_ID = 7


def _token(permissions: dict, member: bool = True, mcp: bool = False) -> SimpleNamespace:
    """Stand-in for a loaded APIToken; permission logic is the real model method."""
    token = SimpleNamespace(
        id=1,
        permissions=permissions,
        namespace_id=NS_ID,
        namespace=SimpleNamespace(name=NAMESPACE),
        oauth_client_id="client-1" if mcp else None,
        user=SimpleNamespace(
            id=1,
            name="alice",
            namespaces=[SimpleNamespace(id=NS_ID, name=NAMESPACE)] if member else [],
        ),
    )
    token.has_permission = lambda resource, action: APIToken.has_permission(token, resource, action)
    return token


@contextmanager
def _auth(token: SimpleNamespace, role_endpoints: dict | None):
    """Patch DB access: the token lookup and the namespace member (with one role)."""
    nsp_user = None
    if role_endpoints is not None:
        nsp_user = SimpleNamespace(name="alice", roles=[SimpleNamespace(endpoints=role_endpoints)])
    with (
        patch("tenant.utils.auth_api_token.load_active_api_token", return_value=token),
        patch("tenant.utils.auth_api_token.ensure_enabled"),
        patch("tenant.utils.auth_api_token.get_root_db_session", lambda: iter([MagicMock()])),
        patch("shared.security.namespace_rbac.resolve_namespace_member", return_value=nsp_user),
    ):
        yield


async def _call(token, role, method="POST", path="/api/v1/plays/deploy"):
    with _auth(token, role):
        return await get_namespace_context_api_token(_request(method, path), "tauto_x", NAMESPACE)


async def test_token_and_role_both_allow_write():
    ctx = await _call(_token({"plays": ["read", "write"]}), {"plays": "rw"})
    assert ctx.namespace == NAMESPACE
    assert ctx.is_api_token_auth


async def test_role_downgrade_applies_to_existing_token():
    with pytest.raises(HTTPException) as exc:
        await _call(_token({"plays": ["read", "write"]}), {"plays": "r"})
    assert exc.value.status_code == 403


async def test_token_ceiling_still_applies_when_role_is_wider():
    with pytest.raises(HTTPException) as exc:
        await _call(_token({"plays": ["read"]}), {"plays": "rwd"})
    assert exc.value.status_code == 403


async def test_reads_still_work_after_downgrade():
    ctx = await _call(_token({"plays": ["read", "write"]}), {"plays": "r"}, "GET", "/api/v1/plays")
    assert ctx.namespace == NAMESPACE


async def test_user_removed_from_namespace_is_denied():
    with pytest.raises(HTTPException) as exc:
        await _call(_token({"plays": ["read", "write"]}, member=False), {"plays": "rw"})
    assert exc.value.status_code == 404


async def test_user_without_roles_is_denied():
    with pytest.raises(HTTPException) as exc:
        await _call(_token({"plays": ["read"]}), None, "GET", "/api/v1/plays")
    assert exc.value.status_code == 403


# ── MCP connections: same rule, denials worded for the assistant ──


async def _detail(token, role, method="GET", path="/api/v1/hosts"):
    with pytest.raises(HTTPException) as exc:
        await _call(token, role, method, path)
    return exc.value.status_code, exc.value.detail


async def test_mcp_blocked_when_role_has_no_hosts_read():
    # The connection allows reading hosts, but the user's role no longer does.
    code, detail = await _detail(_token({"hosts": ["read"]}, mcp=True), {"plays": "rw"})
    assert code == 403
    assert detail.startswith(f"Your role in {NAMESPACE} doesn't allow read on hosts")


async def test_mcp_connection_without_the_permission_points_to_edit_access():
    code, detail = await _detail(
        _token({"runs": ["read"]}, mcp=True), {"runs": "rw"}, "POST", "/api/v1/plays/x/run"
    )
    assert code == 403
    assert "This connection doesn't allow write on runs" in detail and "Edit access" in detail


async def test_token_for_another_namespace_is_rejected():
    token = _token({"plays": ["read"]})
    token.namespace = SimpleNamespace(name="other")
    code, _ = await _detail(token, {"plays": "r"}, "GET", "/api/v1/plays")
    assert code == 403
