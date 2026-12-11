"""Statistics routes against real PostgreSQL (they use ``to_char`` and percentiles).

Expected values are computed by hand from the seed below, so these tests pin
behaviour across refactors of the aggregation queries.
"""

import os
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from shared.models.bases import TenantBase
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.routes.v1 import statistics
from tenant.utils.auth_context import NamespaceContext, get_namespace_context

pytestmark = pytest.mark.integration

_DB = f"tauto_stats_{uuid4().hex[:8]}"


def _url(db: str) -> str:
    return (
        f"postgresql+psycopg://{os.environ['DB_USER']}:{os.environ['DB_PASSWORD']}"
        f"@{os.environ['DB_HOST']}:{os.environ['DB_PORT']}/{db}"
    )


@pytest.fixture(scope="module")
def stats_session():
    admin = create_engine(_url(os.environ["ADMIN_DB_NAME"]), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{_DB}"'))
    engine = create_engine(_url(_DB))
    try:
        TenantBase.metadata.create_all(engine)
        session = sessionmaker(bind=engine)()
        _seed(session)
        yield session
        session.close()
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{_DB}" WITH (FORCE)'))
        admin.dispose()


def _at(day: int) -> datetime:
    return datetime(2026, 9, day, 12, tzinfo=UTC)


def _run(runnedAt: datetime, **fields) -> Run:
    run = Run(**fields)
    run.runnedAt = runnedAt  # init=False column (server default)
    return run


def _seed(session) -> None:
    deploy, backup = Play(name="deploy"), Play(name="backup")
    session.add_all(
        [
            deploy,
            backup,
            _run(name="r1", play=deploy, status="succeeded", runnedBy="alice", runnedAt=_at(1),
                duration_seconds=10, queue_duration_seconds=2, execution_target="tauto"),
            _run(name="r2", play=deploy, status="failed", runnedBy="bob", runnedAt=_at(1),
                duration_seconds=20, queue_duration_seconds=4, execution_target="customer",
                runner_name="deploy"),
            _run(name="r3", play=backup, status="succeeded", runnedBy="alice", runnedAt=_at(2),
                duration_seconds=30, execution_target="tauto", vpn_cleanup_token="tskey-id"),
            _run(name="r4", play=backup, status="running", runnedBy="alice", runnedAt=_at(2)),
        ]
    )  # fmt: skip
    session.commit()


@pytest.fixture
def client(stats_session, monkeypatch):
    app = FastAPI()
    app.include_router(statistics.router)
    app.dependency_overrides[get_namespace_context] = lambda: NamespaceContext(
        user=SimpleNamespace(name="alice"), namespace="tenant-a"
    )
    monkeypatch.setattr(statistics, "get_db_session", lambda _ns: iter([stats_session]))
    return TestClient(app)


def test_overview(client):
    resp = client.get("/api/v1/statistics?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["counts"]["plays"] == 2
    assert data["counts"]["runs"] == 4
    assert data["runs"]["byStatus"] == {"succeeded": 2, "failed": 1, "running": 1}
    assert data["runs"]["dailyCompleted"] == [
        {"date": "2026-09-01", "failed": 1, "succeed": 1},
        {"date": "2026-09-02", "failed": 0, "succeed": 1},
    ]
    assert data["execution_time"] == {
        "total_seconds": 60.0,
        "tauto_seconds": 40.0,
        "customer_seconds": 20.0,
        "average_seconds": 20.0,
        "average_queue_seconds": 3.0,
    }


def test_execution_metrics(client):
    resp = client.get("/api/v1/statistics/execution-metrics?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["summary"]["run_count"] == 4
    assert body["summary"]["total_seconds"] == 60.0
    # percentile_cont over 10, 20, 30: interpolated, not nearest rank.
    assert body["summary"]["median_seconds"] == 20.0
    assert body["summary"]["p95_seconds"] == 29.0
    assert [p["period"] for p in body["time_series"]] == ["2026-09-01", "2026-09-02"]
    assert [r["name"] for r in body["top_runs"]][:3] == ["r3", "r2", "r1"]


def test_execution_metrics_lists_and_filters_by_runner(client):
    everything = client.get("/api/v1/statistics/execution-metrics?namespace=tenant-a").json()
    one = client.get("/api/v1/statistics/execution-metrics?namespace=tenant-a&runner=deploy").json()

    assert everything["runners"] == ["deploy"]
    assert (one["summary"]["run_count"], one["summary"]["total_seconds"]) == (1, 20.0)
    assert one["runners"] == ["deploy"]  # options stay complete when filtered


def test_run_distribution_filters_by_runner(client):
    resp = client.get(
        "/api/v1/statistics/run-distribution?namespace=tenant-a&group_by=status&runner=deploy"
    )

    assert resp.status_code == 200, resp.text
    assert {row["label"]: row["count"] for row in resp.json()["data"]} == {"failed": 1}


def test_run_distribution_by_target(client):
    resp = client.get("/api/v1/statistics/run-distribution?namespace=tenant-a&group_by=target")

    assert resp.status_code == 200, resp.text
    by_label = {row["label"]: row for row in resp.json()["data"]}
    assert by_label["Managed cluster"]["count"] == 2
    # Each named external runner is its own slice.
    assert by_label["deploy"]["total_duration_seconds"] == 20.0
    assert "External runner" not in by_label


def test_run_flow(client):
    resp = client.get("/api/v1/statistics/run-flow?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    links = {(link["source"], link["target"]): link["value"] for link in resp.json()["links"]}
    assert links[("deploy", "failed")] == 1
    assert links[("backup", "succeeded")] == 1
    # A runner named like a play stays its own node — no deploy -> deploy cycle.
    assert links[("Runner deploy", "deploy")] == 1
    assert links[("Managed cluster", "deploy")] == 1


def test_runs_drawer_hides_secret_and_names_play(client):
    resp = client.get("/api/v1/statistics/runs?namespace=tenant-a&status=succeeded")

    assert resp.status_code == 200, resp.text
    rows = resp.json()["data"]
    assert [(r["name"], r["play"]) for r in rows] == [("r3", "backup"), ("r1", "deploy")]
    assert "vpn_cleanup_token" not in resp.text


def test_runs_drawer_paginates(client):
    first = client.get("/api/v1/statistics/runs?namespace=tenant-a&status=succeeded&page_size=1")
    second = client.get(
        "/api/v1/statistics/runs?namespace=tenant-a&status=succeeded&page_size=1&page=2"
    )

    assert first.status_code == 200, first.text
    assert first.json()["meta"] == {"total_count": 2, "page": 1, "page_size": 1}
    assert [r["name"] for r in first.json()["data"]] == ["r3"]
    assert [r["name"] for r in second.json()["data"]] == ["r1"]
