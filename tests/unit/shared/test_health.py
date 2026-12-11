"""build_health_router — services drive /health status, features are informational.

Regression target: a disabled/degraded optional feature must never flip the
overall /health status, or a misconfigured feature (e.g. missing Stripe key)
would take an otherwise-healthy app out of load-balancer rotation.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.routes.health import FeatureCheck, build_health_router

pytestmark = pytest.mark.unit


def _client(mocker, *, redis_up=True, db_up=None, features=(), extra_checks=None) -> TestClient:
    mocker.patch("shared.routes.health.check_session_health", return_value=redis_up)
    if db_up is not None:
        mocker.patch("shared.routes.health._probe_db", return_value=db_up)
    app = FastAPI()
    db_name = "some_db" if db_up is not None else None
    app.include_router(
        build_health_router(db_name=db_name, extra_checks=extra_checks, features=features)
    )
    return TestClient(app)


def test_all_services_up_returns_healthy(mocker):
    resp = _client(mocker, redis_up=True).get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["services"]["redis"]["status"] == "up"
    assert body["features"] == {}


def test_service_down_returns_degraded(mocker):
    resp = _client(mocker, redis_up=False).get("/health")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["services"]["redis"]["status"] == "down"


def test_feature_disabled_when_env_unset(mocker, monkeypatch):
    monkeypatch.delenv("TEST_FEATURE_ENABLED", raising=False)
    resp = _client(mocker, features=[FeatureCheck("thing", "TEST_FEATURE_ENABLED")]).get("/health")

    assert resp.status_code == 200
    assert resp.json()["features"]["thing"] == {"enabled": False, "status": "disabled"}


def test_feature_without_dependency_ignores_unrelated_service_state(mocker, monkeypatch):
    monkeypatch.setenv("TEST_FEATURE_ENABLED", "true")
    resp = _client(
        mocker, redis_up=False, features=[FeatureCheck("thing", "TEST_FEATURE_ENABLED")]
    ).get("/health")

    # Overall status still reflects the down service, but the feature itself
    # has no declared dependency, so it reports "ok" regardless.
    assert resp.status_code == 503
    assert resp.json()["features"]["thing"] == {"enabled": True, "status": "ok"}


def test_feature_degraded_when_dependency_down(mocker, monkeypatch):
    monkeypatch.setenv("TEST_FEATURE_ENABLED", "true")
    resp = _client(
        mocker,
        db_up=False,
        features=[FeatureCheck("thing", "TEST_FEATURE_ENABLED", depends_on=("database",))],
    ).get("/health")

    assert resp.status_code == 503
    assert resp.json()["features"]["thing"] == {"enabled": True, "status": "degraded"}


def test_ready_reports_first_down_service(mocker):
    resp = _client(mocker, redis_up=False).get("/ready")

    assert resp.status_code == 503
    assert resp.json() == {"ready": False, "reason": "redis unavailable"}


def test_live_always_ok(mocker):
    resp = _client(mocker, redis_up=False).get("/live")

    assert resp.status_code == 200
    assert resp.json() == {"alive": True}
