"""
Schedule Sweep

Fires due play and workflow schedules. One thread per replica wakes every
SCHEDULE_SWEEP_INTERVAL_SECONDS (default 30 s, jittered), claims tenant
namespaces one advisory lock each (``claim_each``, as the run reconciler does)
and starts a run for every enabled schedule whose ``next_run_at`` has passed.

A schedule fires through a conditional ``UPDATE ... WHERE next_run_at = <old>``
that moves it to its next fire time *before* the run starts: only the replica
whose update matched launches, so a tick runs at most once even if two
replicas see the same row. Ticks missed while the API was down collapse into
one run (the next time is computed from now), never a catch-up burst.
"""

import os
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy.orm import object_session

from shared.crypto.fernet import cipher_for_session
from shared.database.engine import ROOT_DB_NAME
from shared.database.locks import claim_each
from shared.database.session import background_session_scope
from shared.env import fernet_secret_key
from shared.observability.logging import get_logger
from shared.sweeps import jittered_interval
from tenant.models.Schedule import Schedule
from tenant.services.inventory_sync import fire_due_inventory_syncs
from tenant.services.schedule_service import next_fire
from tenant.services.survey import load_overrides
from tenant.services.workflow_engine import advance_active_workflows

logger = get_logger(__name__)

SCHEDULE_SWEEP_INTERVAL_SECONDS = int(os.getenv("SCHEDULE_SWEEP_INTERVAL_SECONDS", "30"))

_executor: ThreadPoolExecutor | None = None
_future: Future | None = None
_stop_event = Event()


def _lock_name(namespace: str) -> str:
    return f"schedule-sweep:{namespace}"


def _notify_not_started(namespace: str, schedule: Schedule, error: str) -> None:
    """Nobody watches a schedule fire: a run that never started must be told
    (a started one that fails notifies on its own)."""
    from tenant.services.run_notifications import notify_launch_failed

    if schedule.workflow is not None:
        path = f"/workflows/get/{quote(schedule.workflow.name)}"
    elif schedule.play is not None:
        path = f"/plays/get/{quote(schedule.play.name)}"
    else:
        path = "/plays"
    notify_launch_failed(namespace, "schedule", schedule.name, error, path)


def _launch(namespace: str, schedule: Schedule, fernet_key: str) -> tuple[str, str]:
    """Start the schedule's run; return (run name, error) — one of them empty."""
    from tenant.services.billing_gate import ensure_runs_allowed
    from tenant.services.job_naming import generate_job_name
    from tenant.services.playbook_runner import PlaybookRunner
    from tenant.services.run_events import record_run_event

    if schedule.workflow_id is not None:
        return _launch_workflow(namespace, schedule)
    play = schedule.play
    if play is None:
        return "", "The play no longer exists"
    try:
        launch = load_overrides(
            schedule.overrides or "",
            cipher_for_session(object_session(schedule)),
            survey=play.survey,
        )
    except ValueError as e:  # SurveyError, or a stored launch that no longer validates
        return "", str(e)
    try:
        ensure_runs_allowed(namespace)
        result = PlaybookRunner().run(
            play,
            fernet_key,
            generate_job_name(play.name),
            namespace,
            f"schedule:{schedule.name}"[:64],
            launch=launch,
        )
    except HTTPException as e:
        detail = e.detail if isinstance(e.detail, str) else str(e.detail)
        return "", detail
    if not result.success and result.status_code >= 400:
        return result.run_name or "", result.message
    record_run_event(namespace, "started")
    return result.run_name or "", ""


def _launch_workflow(namespace: str, schedule: Schedule) -> tuple[str, str]:
    """Start the schedule's workflow run; return (run name, error) — one of them empty."""
    from tenant.services.billing_gate import ensure_runs_allowed
    from tenant.services.workflow_engine import start_workflow

    workflow = schedule.workflow
    if workflow is None:
        return "", "The workflow no longer exists"
    if not workflow.graph.get("nodes"):
        return "", "The workflow is empty"
    try:
        ensure_runs_allowed(namespace)
    except HTTPException as e:
        return "", e.detail if isinstance(e.detail, str) else str(e.detail)
    session = object_session(schedule)
    assert session is not None
    run = start_workflow(session, namespace, workflow, f"schedule:{schedule.name}"[:64])
    return run.name, ""


def fire_due_schedules(namespace: str, now: datetime, fernet_key: str) -> int:
    """Start a run for each due schedule in *namespace*; return how many fired."""
    fired = 0
    # Un-pooled: this sweep visits every tenant each tick (see the scope).
    with background_session_scope(namespace) as session:
        # Read every due row's fire time up front: after a commit the ORM
        # reloads rows, and comparing against a value another replica already
        # moved forward would match and fire the tick twice.
        due = [
            (row.id, row.next_run_at, row.cron, row.timezone)
            for row in session.query(Schedule).filter(
                Schedule.enabled.is_(True), Schedule.next_run_at <= now
            )
        ]
        for schedule_id, seen_next, cron, timezone in due:
            claimed = (
                session.query(Schedule)
                .filter(Schedule.id == schedule_id, Schedule.next_run_at == seen_next)
                .update({"next_run_at": next_fire(cron, timezone, now)}, synchronize_session=False)
            )
            session.commit()
            if not claimed:
                continue  # another replica fired this tick
            schedule = session.get(Schedule, schedule_id)
            if schedule is None:
                continue  # deleted since the due query
            try:
                run_name, error = _launch(namespace, schedule, fernet_key)
            except Exception:
                logger.exception(
                    "schedule.launch_failed", namespace=namespace, schedule_id=schedule_id
                )
                run_name, error = "", "Internal error while starting the run"
            session.query(Schedule).filter(Schedule.id == schedule_id).update(
                {"last_run_at": now, "last_run_name": run_name, "last_error": error[:1024]},
                synchronize_session=False,
            )
            session.commit()
            if error and not run_name:
                _notify_not_started(namespace, schedule, error)
            fired += 1
            logger.info(
                "schedule.fired",
                namespace=namespace,
                schedule_id=schedule_id,
                run_name=run_name,
                error=error or None,
            )
    return fired


def _record_sweep_completed() -> None:
    """Staleness gauge: a dead sweep thread fails silently otherwise."""
    try:
        from shared.observability.metrics import gauge

        gauge(
            "tauto_last_schedule_sweep_timestamp_seconds",
            "Unix timestamp of the last completed schedule sweep",
            "s",
        ).set(time.time())
    except Exception:
        pass


def _sweep_loop() -> None:
    from tenant.services.run_reconciler import _discover_tenant_namespaces

    fernet_key = fernet_secret_key()
    while not _stop_event.is_set():
        try:
            now = datetime.now(UTC)
            claimed = failed = 0
            for ns in claim_each(ROOT_DB_NAME, _discover_tenant_namespaces(), _lock_name):
                claimed += 1
                try:
                    fire_due_schedules(ns, now, fernet_key)
                    fire_due_inventory_syncs(ns, now)
                    # Approval timeouts, and runs whose end hook was lost.
                    advance_active_workflows(ns)
                except Exception as e:
                    failed += 1
                    logger.error("schedule_sweep.namespace_failed", namespace=ns, error=e)
            # Not when every namespace failed: the staleness alert on this gauge
            # is the only signal that schedules have stopped firing.
            if not claimed or failed < claimed:
                _record_sweep_completed()
        except Exception as e:
            logger.error("schedule_sweep.failed", error=e)
        if _stop_event.wait(jittered_interval(SCHEDULE_SWEEP_INTERVAL_SECONDS)):
            break


def start_schedule_sweep() -> None:
    """Start the background schedule thread (idempotent)."""
    global _executor, _future
    if _future and not _future.done():
        return
    _stop_event.clear()
    _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tauto-schedule-sweep")
    _future = _executor.submit(_sweep_loop)
    logger.info("schedule_sweep.started", interval=SCHEDULE_SWEEP_INTERVAL_SECONDS)


def stop_schedule_sweep() -> None:
    """Signal the schedule thread to stop and shut down its executor."""
    global _executor, _future
    _stop_event.set()
    if _future:
        _future.result(timeout=10)
        _future = None
    if _executor:
        _executor.shutdown(wait=True)
        _executor = None
