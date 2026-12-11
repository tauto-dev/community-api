"""The SSO session hook: cloud installs it, community skips, cloud without it fails closed."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.routes.v1 import auth_session
from shared.security import namespace_rbac, sso_session_hook
from shared.security.auth import get_current_user
from shared.security.jwt import create_jwt_token

pytestmark = pytest.mark.unit

USER = SimpleNamespace(id=1, name="alice", token_version=0)


class _SessionScope:
    def __init__(self, app, data):
        self.app, self.data = app, data

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope["session"] = self.data
        await self.app(scope, receive, send)


@pytest.fixture
def hook_slot(monkeypatch):
    monkeypatch.setattr(sso_session_hook, "_hook", None)


def _refresh(monkeypatch, secret_key, *, raise_server_exceptions=False):
    monkeypatch.setattr(auth_session, "mark_active", lambda *_a: None)
    monkeypatch.setattr(auth_session, "last_sso_login", lambda _uid: ("ns", 7))
    app = FastAPI()
    app.state.secret_key = secret_key
    app.include_router(auth_session.router)
    app.dependency_overrides[get_current_user] = lambda: USER
    app.dependency_overrides[get_root_db] = lambda: MagicMock()
    app.add_middleware(_SessionScope, data={"user_id": 1})
    token, _ = create_jwt_token(1, secret_key)
    client = TestClient(app, raise_server_exceptions=raise_server_exceptions)
    return client.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {token}"})


def test_refresh_without_hook_raises_in_cloud(hook_slot, monkeypatch, secret_key):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    with pytest.raises(RuntimeError):  # the real error, not just a 500
        _refresh(monkeypatch, secret_key, raise_server_exceptions=True)


def test_refresh_without_hook_skips_in_community(hook_slot, community, monkeypatch, secret_key):
    assert _refresh(monkeypatch, secret_key).status_code == 200


def test_refresh_calls_installed_hook(hook_slot, monkeypatch, secret_key):
    seen = []

    class Hook:
        async def refresh(self, user, namespace, connection_id):
            seen.append((user.id, namespace, connection_id))

    sso_session_hook.install(Hook())
    assert _refresh(monkeypatch, secret_key).status_code == 200
    assert seen == [(1, "ns", 7)]


def test_namespace_rbac_still_enforces_sso_gate(monkeypatch):
    monkeypatch.setattr(namespace_rbac.DatabaseManager, "database_exists", lambda _ns: True)
    monkeypatch.setattr(namespace_rbac, "get_db_session", lambda _ns: iter([MagicMock()]))
    monkeypatch.setattr(namespace_rbac, "is_sso_enforced", lambda _db: True)
    monkeypatch.setattr(namespace_rbac, "is_sso_verified", lambda *_a: False)
    with pytest.raises(HTTPException) as exc:
        namespace_rbac.resolve_namespace_member(USER, "acme")
    assert exc.value.status_code == 403
    assert exc.value.headers == {"X-SSO-Required": "acme"}
