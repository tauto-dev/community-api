"""Play schedules: cron rules, and the sweep that fires them exactly once."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest

from tenant.models.Play import Play
from tenant.models.Schedule import Schedule
from tenant.services import schedule_sweep
from tenant.services.run_overrides import RunOverrides
from tenant.services.runner_types import JobResult
from tenant.services.schedule_service import next_fire, validate_cron

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 2, 10, 0, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("cron", "timezone", "message"),
    [
        ("0 3 * *", "UTC", "five fields"),
        ("0 3 * * * *", "UTC", "five fields"),
        ("99 3 * * *", "UTC", "Invalid cron"),
        ("0 3 * * *", "Mars/Olympus", "Unknown timezone"),
    ],
)
def test_validate_cron_rejects_unusable_schedules(cron, timezone, message):
    with pytest.raises(ValueError, match=message):
        validate_cron(cron, timezone)


def test_next_fire_reads_the_cron_in_the_schedule_timezone():
    # 03:00 in Paris is 02:00 UTC in winter (CET, UTC+1).
    assert next_fire("0 3 * * *", "Europe/Paris", NOW) == datetime(2026, 11, 3, 2, 0, tzinfo=UTC)
    assert next_fire("*/15 * * * *", "UTC", NOW) == datetime(2026, 11, 2, 10, 15, tzinfo=UTC)


@pytest.fixture
def sweep(tenant_db, monkeypatch):
    """fire_due_schedules against the test DB, with the runner recorded."""

    @contextmanager
    def scope(_namespace):
        yield tenant_db

    monkeypatch.setattr(schedule_sweep, "background_session_scope", scope)
    monkeypatch.setattr("tenant.services.billing_gate.ensure_runs_allowed", lambda ns: None)
    monkeypatch.setattr("tenant.services.run_events.record_run_event", lambda *a: None)
    calls = []

    def fake_run(self, play, fernet_key, job_name, namespace, user_id, **kwargs):
        calls.append((play.name, user_id, kwargs.get("launch")))
        return JobResult("started", 200, run_name=f"{play.name}-run")

    monkeypatch.setattr("tenant.services.playbook_runner.PlaybookRunner.run", fake_run)
    return calls


def _schedule(tenant_db, **fields):
    play = Play(name="deploy")
    schedule = Schedule(
        **{
            "name": "nightly",
            "cron": "0 3 * * *",
            "next_run_at": NOW - timedelta(minutes=1),
            **fields,
        }
    )
    schedule.play = play
    tenant_db.add(schedule)
    tenant_db.commit()
    return schedule


def test_a_due_schedule_runs_once_and_moves_to_its_next_time(tenant_db, sweep):
    schedule = _schedule(
        tenant_db, overrides=RunOverrides(limit="web").model_dump_json(exclude_defaults=True)
    )

    assert schedule_sweep.fire_due_schedules("tenant-a", NOW, "key") == 1
    assert schedule_sweep.fire_due_schedules("tenant-a", NOW, "key") == 0

    assert sweep == [("deploy", "schedule:nightly", RunOverrides(limit="web"))]
    tenant_db.refresh(schedule)
    assert schedule.next_run_at.replace(tzinfo=UTC) == datetime(2026, 11, 3, 3, 0, tzinfo=UTC)
    assert (schedule.last_run_name, schedule.last_error) == ("deploy-run", "")


def test_disabled_and_future_schedules_do_not_run(tenant_db, sweep):
    _schedule(tenant_db, enabled=False)
    tenant_db.add(
        Schedule(
            name="later",
            cron="0 3 * * *",
            next_run_at=NOW + timedelta(hours=1),
            play=Play(name="p2"),
        )
    )
    tenant_db.commit()

    assert schedule_sweep.fire_due_schedules("tenant-a", NOW, "key") == 0
    assert sweep == []


def test_a_tick_another_replica_already_fired_is_skipped(tenant_db, sweep, monkeypatch):
    schedule = _schedule(tenant_db)
    real_next_fire = schedule_sweep.next_fire

    def other_replica_fires_first(cron, timezone, after):
        # Between our due query and our claim, another replica moves the row.
        tenant_db.query(Schedule).filter_by(id=schedule.id).update(
            {"next_run_at": NOW + timedelta(days=1)}, synchronize_session=False
        )
        return real_next_fire(cron, timezone, after)

    monkeypatch.setattr(schedule_sweep, "next_fire", other_replica_fires_first)

    assert schedule_sweep.fire_due_schedules("tenant-a", NOW, "key") == 0
    assert sweep == []


def test_a_launch_failure_is_kept_on_the_schedule(tenant_db, sweep, monkeypatch):
    from fastapi import HTTPException

    def blocked(namespace):
        raise HTTPException(status_code=402, detail="Billing: add a payment method")

    monkeypatch.setattr("tenant.services.billing_gate.ensure_runs_allowed", blocked)
    notified = []
    monkeypatch.setattr(
        "tenant.services.run_notifications.notify_launch_failed",
        lambda *args: notified.append(args),
    )
    schedule = _schedule(tenant_db)

    assert schedule_sweep.fire_due_schedules("tenant-a", NOW, "key") == 1

    tenant_db.refresh(schedule)
    assert schedule.last_error == "Billing: add a payment method"
    # Nobody watches a schedule fire: a run that never started is notified.
    assert notified == [
        ("tenant-a", "schedule", "nightly", "Billing: add a payment method", "/plays/get/deploy")
    ]
    assert sweep == []
    assert schedule.next_run_at.replace(tzinfo=UTC) > NOW  # still re-armed


def test_a_due_workflow_schedule_starts_the_workflow_once(tenant_db, sweep, monkeypatch):
    from tenant.models.Workflow import Workflow

    started = []

    def fake_start(db, namespace, workflow, user):
        started.append((workflow.name, user))
        return type("R", (), {"name": f"{workflow.name}-run"})()

    monkeypatch.setattr("tenant.services.workflow_engine.start_workflow", fake_start)
    workflow = Workflow(name="release", graph={"nodes": [{"key": "a"}], "edges": []})
    schedule = Schedule(name="nightly", cron="0 3 * * *", next_run_at=NOW - timedelta(minutes=1))
    schedule.workflow = workflow
    tenant_db.add(schedule)
    tenant_db.commit()

    assert schedule_sweep.fire_due_schedules("tenant-a", NOW, "key") == 1
    assert schedule_sweep.fire_due_schedules("tenant-a", NOW, "key") == 0

    assert started == [("release", "schedule:nightly")]
    assert sweep == []  # no play run
    tenant_db.refresh(schedule)
    assert (schedule.last_run_name, schedule.last_error) == ("release-run", "")


def test_an_empty_workflow_is_kept_as_the_schedule_error(tenant_db, sweep):
    from tenant.models.Workflow import Workflow

    schedule = Schedule(name="nightly", cron="0 3 * * *", next_run_at=NOW - timedelta(minutes=1))
    schedule.workflow = Workflow(name="release")
    tenant_db.add(schedule)
    tenant_db.commit()

    schedule_sweep.fire_due_schedules("tenant-a", NOW, "key")

    tenant_db.refresh(schedule)
    assert (schedule.last_run_name, schedule.last_error) == ("", "The workflow is empty")


def test_a_schedule_needs_exactly_one_target(tenant_db):
    from sqlalchemy.exc import IntegrityError

    tenant_db.add(Schedule(name="orphan", cron="0 3 * * *"))
    with pytest.raises(IntegrityError):
        tenant_db.commit()
    tenant_db.rollback()
