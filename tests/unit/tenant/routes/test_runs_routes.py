"""Runs routes return the documented response shapes."""

import pytest

from tenant.models.Host import Host
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.models.RunResourceSnapshot import RunResourceSnapshot
from tenant.routes.v1 import runs

pytestmark = pytest.mark.unit

LIST_URL = "/api/v1/runs?namespace=tenant-a"


def _seed_runs(tenant_db, count: int, start: int = 0) -> None:
    for i in range(start, start + count):
        play = Play(name=f"play-{i}")
        tenant_db.add_all(
            [play, Run(name=f"run-{i}", play=play, status="success", vpn_cleanup_token="tskey-id")]
        )
    tenant_db.flush()


def test_list_shape_and_no_secret(route_client, tenant_db):
    _seed_runs(tenant_db, 1)
    resp = route_client(runs).get(LIST_URL)

    assert resp.status_code == 200, resp.text
    row = resp.json()["data"][0]
    assert row["play"] == "play-0"
    assert row["queue_duration_seconds"] is None
    assert "vpn_cleanup_token" not in row


def test_delete_all_keeps_active_runs_and_removes_children(route_client, tenant_db):
    _seed_runs(tenant_db, 2)
    done = tenant_db.query(Run).filter_by(name="run-0").one()
    tenant_db.add_all(
        [
            Run(name="live", status="running"),
            RunResourceSnapshot(run_id=done.id, resource_type="host", resource_name="web"),
        ]
    )
    tenant_db.flush()

    resp = route_client(runs).delete(LIST_URL)

    assert resp.status_code == 200, resp.text
    tenant_db.expire_all()
    assert [r.name for r in tenant_db.query(Run).all()] == ["live"]
    assert tenant_db.query(RunResourceSnapshot).count() == 0


def test_delete_all_statement_count_does_not_grow_with_runs(route_client, tenant_db, count_queries):
    client = route_client(runs)

    def statements_for(count: int, start: int) -> int:
        _seed_runs(tenant_db, count, start=start)
        tenant_db.expire_all()
        with count_queries() as statements:
            assert client.delete(LIST_URL).status_code == 200
        return len(statements)

    # Regression: every run was loaded, then deleted and committed one by one.
    assert statements_for(1, start=0) == statements_for(5, start=10)


def test_list_query_count_is_constant(route_client, tenant_db, count_queries):
    client = route_client(runs)

    def queries() -> int:
        tenant_db.expire_all()
        with count_queries() as statements:
            assert client.get(LIST_URL).status_code == 200
        return len(statements)

    _seed_runs(tenant_db, 1)
    one = queries()
    _seed_runs(tenant_db, 4, start=1)

    # Regression: play and unloaded columns were lazy-loaded once per row (N+1).
    assert queries() == one


def test_detail_flags_deleted_resources(route_client, tenant_db):
    _seed_runs(tenant_db, 1)
    run = tenant_db.query(Run).filter_by(name="run-0").one()
    host = Host(name="web")
    tenant_db.add(host)
    tenant_db.flush()
    tenant_db.add_all(
        [
            RunResourceSnapshot(
                run_id=run.id, resource_type="hosts", resource_id=host.id, resource_name="web"
            ),
            # Same resource twice: deduplicated.
            RunResourceSnapshot(
                run_id=run.id, resource_type="hosts", resource_id=host.id, resource_name="web"
            ),
            RunResourceSnapshot(
                run_id=run.id, resource_type="hosts", resource_id=999, resource_name="gone"
            ),
        ]
    )
    tenant_db.flush()

    resp = route_client(runs).get("/api/v1/runs/run-0?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert "vpn_cleanup_token" not in data
    assert data["play"] == "play-0"
    assert data["logs_truncated"] is False
    resources = {r["resource_name"]: r for r in data["related_resources"]}
    assert set(resources) == {"web", "gone"}
    assert resources["web"]["exists"] is True
    assert resources["gone"]["exists"] is False
    assert resources["gone"]["deleted_message"] == "Related host has been deleted"


def _seed_targets(tenant_db) -> None:
    tenant_db.add_all(
        [
            Run(name="r-app", status="succeeded", execution_target="tauto"),
            Run(name="r-eu", status="succeeded", execution_target="customer", runner_name="eu"),
            Run(name="r-us", status="failed", execution_target="customer", runner_name="us"),
            Run(name="r-eu2", status="running", execution_target="customer", runner_name="eu"),
        ]
    )
    tenant_db.flush()


@pytest.mark.parametrize(
    ("runner", "expected"),
    [("eu", {"r-eu", "r-eu2"}), ("us", {"r-us"}), ("tauto", {"r-app"})],
)
def test_list_filters_by_runner(route_client, tenant_db, runner, expected):
    _seed_targets(tenant_db)

    resp = route_client(runs).get(f"{LIST_URL}&runner={runner}")

    assert resp.status_code == 200, resp.text
    assert {row["name"] for row in resp.json()["data"]} == expected


def test_runner_names_come_from_run_history(route_client, tenant_db):
    _seed_targets(tenant_db)

    resp = route_client(runs).get("/api/v1/runs/runners?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == ["eu", "us"]


def test_detail_includes_per_host_results_and_commit(route_client, tenant_db):
    from tenant.models.RunHostResult import RunHostResult

    _seed_runs(tenant_db, 1)
    run = tenant_db.query(Run).filter_by(name="run-0").one()
    run.scm_revision = "0123456789abcdef"
    tenant_db.add_all(
        [
            RunHostResult(run_id=run.id, host="10.0.0.2", ok=1, failed=1, unreachable=0),
            RunHostResult(run_id=run.id, host="10.0.0.1", ok=3, changed=2),
        ]
    )
    tenant_db.flush()

    data = route_client(runs).get("/api/v1/runs/run-0?namespace=tenant-a").json()["data"]

    assert data["scm_revision"] == "0123456789abcdef"
    assert [(r["host"], r["changed"], r["failed"]) for r in data["host_results"]] == [
        ("10.0.0.1", 2, 0),
        ("10.0.0.2", 0, 1),
    ]


def test_detail_has_no_drift_for_apply_runs(route_client, tenant_db):
    _seed_runs(tenant_db, 1)

    data = route_client(runs).get("/api/v1/runs/run-0?namespace=tenant-a").json()["data"]

    assert data["check_mode"] is False
    assert data["drift"] is None


def test_detail_includes_the_drift_report_of_a_check_run(route_client, tenant_db):
    from tenant.models.RunHostResult import RunHostResult

    play = Play(name="site")
    before = Run(name="check-1", play=play, status="succeeded", check_mode=True)
    now = Run(name="check-2", play=play, status="succeeded", check_mode=True)
    tenant_db.add_all([play, before])
    tenant_db.flush()
    tenant_db.add(now)
    tenant_db.flush()
    tenant_db.add_all(
        [
            RunHostResult(run_id=before.id, host="web", changed=1, changed_tasks=["copy motd"]),
            RunHostResult(run_id=now.id, host="web", changed=1, changed_tasks=["install curl"]),
        ]
    )
    tenant_db.flush()

    data = route_client(runs).get("/api/v1/runs/check-2?namespace=tenant-a").json()["data"]

    assert data["host_results"][0]["changed_tasks"] == ["install curl"]
    drift = data["drift"]
    assert (drift["baseline_run"], drift["drifted"], drift["new"]) == ("check-1", 1, 0)
    assert drift["hosts"][0]["state"] == "ongoing"
    assert drift["hosts"][0]["tasks_added"] == ["install curl"]
    assert drift["hosts"][0]["tasks_gone"] == ["copy motd"]


def test_detail_carries_the_play_launch_locks(route_client, tenant_db):
    _seed_runs(tenant_db, 2)
    tenant_db.query(Play).filter_by(name="play-0").one().locked_launch_options = ["limit"]
    run = tenant_db.query(Run).filter_by(name="run-1").one()
    run.play = None  # the play was deleted
    tenant_db.flush()
    client = route_client(runs)

    locked = client.get("/api/v1/runs/run-0?namespace=tenant-a").json()["data"]
    orphan = client.get("/api/v1/runs/run-1?namespace=tenant-a").json()["data"]

    assert locked["play_locked_launch_options"] == ["limit"]
    assert orphan["play_locked_launch_options"] == []
