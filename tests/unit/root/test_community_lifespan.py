"""Root startup in the community edition provisions the namespace; /health lists no SaaS features."""

import pytest
from fastapi.testclient import TestClient

from root import app as root_app

pytestmark = pytest.mark.unit

NOOP = [
    "init_telemetry",
    "init_error_tracking",
    "auto_migrate_root",
    "seed_admin_user",
    "seed_admin_namespace_roles",
    "configure_auth",
    "validate_peer_services",
    "start_engine_sweeper",
    "stop_engine_sweeper",
]


@pytest.fixture
def community_env(monkeypatch):
    monkeypatch.setenv("TAUTO_EDITION", "community")
    monkeypatch.setenv("FRONTEND_URL", "https://tauto.example.org")
    monkeypatch.setattr(root_app, "assert_edition_config", lambda: None)
    for name in NOOP:
        monkeypatch.setattr(root_app, name, lambda *a, **k: None)
    monkeypatch.setattr(root_app.DatabaseManager, "require_connection", lambda *a: "test")


@pytest.mark.asyncio
async def test_lifespan_ensures_the_community_namespace(community_env, monkeypatch):
    calls = []
    sessions = []

    class Sess:
        def close(self):
            sessions.append("closed")

    monkeypatch.setattr(root_app.DatabaseManager, "create_session", lambda *a: Sess())
    monkeypatch.setattr(root_app.community, "ensure_namespace", lambda db: calls.append(db))
    app = root_app.create_app()
    async with root_app.lifespan(app):
        pass
    assert len(calls) == 1 and sessions == ["closed"]
    assert app.state.frontend_url == "https://tauto.example.org"


def test_health_reports_no_saas_features_in_community(community_env, monkeypatch):
    monkeypatch.setattr("shared.routes.health.check_session_health", lambda: True)
    monkeypatch.setattr("shared.routes.health._probe_db", lambda name: True)
    body = TestClient(root_app.create_app()).get("/health").json()
    assert body["features"] == {}
