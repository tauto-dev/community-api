"""Run status and live-log state shared by the runner, the monitor and the reconciler.

The Run row is the source of truth; Redis holds the live copy the log endpoint
serves. A terminal run is never overwritten by a late writer.
"""

import os
from datetime import UTC, datetime

from sqlalchemy import func

from shared.cache.client import get_redis
from shared.database.session import session_scope
from shared.observability.logging import get_logger
from tenant.services.run_log_archive import has_archive, iter_legacy, live_tail, run_tail
from tenant.services.run_log_capture import capture_event, persist_archived_facts, scan_metadata
from tenant.services.run_log_events import publish_run_changed
from tenant.services.run_log_parsing import _completion_metadata
from tenant.services.run_termination import (
    TerminationReason,
    build_outcome_notice,
    build_termination_notice,
)
from tenant.services.run_timeout import append_log_notice

logger = get_logger(__name__)

# Statuses a run can never leave. Single source of truth: the Python guard
# (`is_terminal_status`) and the SQL guard (`_update_non_terminal_run`) must
# agree, or a "protected" run is only protected on one of the two paths.
TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")

# Redis key helpers
LOG_REDIS_TTL = int(os.getenv("LOG_REDIS_TTL", "86400"))  # 24h default


def run_log_key(namespace: str, job_name: str) -> str:
    return f"tauto:run_logs:{namespace}:{job_name}"


def run_status_key(namespace: str, job_name: str) -> str:
    return f"tauto:run_status:{namespace}:{job_name}"


def run_log_source_key(namespace: str, job_name: str) -> str:
    return f"tauto:run_log_source:{namespace}:{job_name}"


def normalize_run_status(status: str | None) -> str:
    mapping = {
        "complete": "succeeded",
        "completed": "succeeded",
        "succeeded": "succeeded",
        "success": "succeeded",
        "failed": "failed",
        "error": "failed",
        "stopped": "cancelled",
        "cancelled": "cancelled",
        "pending": "pending",
        "running": "running",
        "timeout": "failed",
        "connection_error": "failed",
    }
    return mapping.get((status or "").lower(), (status or "unknown").lower())


def is_terminal_status(status: str | None) -> bool:
    return normalize_run_status(status) in TERMINAL_STATUSES


def write_live_state(
    namespace: str,
    job_name: str,
    logs: str,
    status: str,
    log_source: str = "db",
    *,
    truncated: bool = False,
) -> None:
    redis = get_redis()
    logs, clipped = live_tail(logs or "")
    encoded = logs.encode()
    previous_logs = redis.set(run_log_key(namespace, job_name), encoded, ex=LOG_REDIS_TTL, get=True)
    redis.set(
        f"tauto:run_log_truncated:{namespace}:{job_name}",
        b"1" if truncated or clipped else b"0",
        ex=LOG_REDIS_TTL,
    )
    previous_status = redis.set(
        run_status_key(namespace, job_name), status.encode(), ex=LOG_REDIS_TTL, get=True
    )
    redis.set(run_log_source_key(namespace, job_name), log_source.encode(), ex=LOG_REDIS_TTL)
    # Live log streams refetch on this; a monitor poll that changed nothing is silent.
    if previous_logs != encoded or previous_status != status.encode():
        publish_run_changed(namespace, job_name, status)


def _update_non_terminal_run(session, job_name: str, values: dict, notify: bool = True) -> int:
    """Apply `values` to a run only while it is still non-terminal; return rowcount.

    The ``WHERE status NOT IN (terminal)`` clause — not a Python re-check of a
    row read moments earlier — is what makes the decision. Two writers on
    different replicas (a monitor poll and a reconciler tick) can both pass a
    read-check before either commits, and the loser's commit would then clobber
    the run's real final status. Rowcount 0 means somebody already finalized it.

    `notify` says whether the write deserves an advisory topology invalidation.
    The monitor rewrites a running run's logs on every poll with an unchanged
    status; publishing on those makes every connected canvas refetch the whole
    topology every few seconds, which is exactly the polling that SSE replaced.
    """
    from tenant.models.Run import Run

    rowcount = (
        session.query(Run)
        .filter(Run.name == job_name, Run.status.notin_(TERMINAL_STATUSES))
        .update(values, synchronize_session=False)
    )
    if rowcount and notify and "status" in values:
        from tenant.services.topology_events import mark_topology_changed

        mark_topology_changed(session)
    if rowcount:
        session.commit()
    else:
        session.rollback()
    return rowcount


def persist_run_state(
    namespace: str,
    job_name: str,
    logs: str,
    status: str,
    log_source: str = "db",
    finished_at: datetime | None = None,
    termination_reason: TerminationReason | None = None,
    preserve_logs: bool = False,
) -> None:
    """Persist live run state to Redis and the Run record.

    A run that already reached a terminal state is never overwritten: late
    writers (monitor thread polling a cancelled job, reconciler racing a
    normal completion) must not flip the status or clobber the final logs —
    including the Redis copy the log endpoint serves.

    `termination_reason` says *why* an abnormal ending happened. It rides the
    same conditional UPDATE as the status, so the first writer to finalize the
    run also fixes its reason — a late writer can never overwrite either.
    """
    from tenant.models.Run import Run

    normalized_status = normalize_run_status(status)
    now = datetime.now(UTC)

    with session_scope(namespace) as session:
        # Read only for log/timing metadata — the conditional UPDATE below,
        # not this row, decides whether the write is allowed to land.
        run = session.query(Run).filter_by(name=job_name).first()
        if not run:
            return

        run_id = run.id

        # A terminal log carries the runner's TAUTO_HOST_FACTS sentinel lines.
        # Keep the raw copy to parse after the status write lands, and scrub the
        # sentinel out of `logs` now so it never reaches stackTrace, Redis or
        # the UI.
        raw_logs_for_facts: str | None = None
        if normalized_status in TERMINAL_STATUSES:
            from tenant.services.host_facts import strip_host_fact_lines

            raw_logs_for_facts = logs
            logs = strip_host_fact_lines(logs)

        archived = run_id is not None and has_archive(session, run_id)
        values: dict = {"status": normalized_status}
        truncated = False
        if archived:
            if termination_reason is not None:
                from tenant.services.run_termination import NOTICE_PREFIX

                notice = (
                    logs[logs.rfind(NOTICE_PREFIX) :]
                    if NOTICE_PREFIX in logs
                    else (build_termination_notice(termination_reason))
                )
                capture_event(session, run_id, notice, source="3-notice:")
            logs, truncated = run_tail(session, run_id)
        elif preserve_logs:
            from tenant.services.run_termination import NOTICE_PREFIX

            notice = logs[logs.rfind(NOTICE_PREFIX) :] if NOTICE_PREFIX in logs else logs
            values["stackTrace"] = func.coalesce(Run.stackTrace, "") + "\n\n" + notice
            if run_id is not None:
                previous, truncated = run_tail(session, run_id)
                logs, clipped = live_tail(append_log_notice(previous, notice))
                truncated = truncated or clipped
        else:
            values["stackTrace"] = logs
        if normalized_status == "running" and not run.started_at:
            values["started_at"] = now
        if normalized_status in TERMINAL_STATUSES:
            metadata = (
                scan_metadata(iter_legacy(session, run_id))
                if preserve_logs and not archived
                else None
            )
            values.update(_completion_metadata(run, finished_at or now, logs, metadata))
            if termination_reason is not None:
                values["termination_reason"] = str(termination_reason)

        # Only a real status transition changes the topology. The read below is
        # from the same transaction; if it is stale because another writer
        # finalized the run first, the conditional UPDATE returns 0 rows and
        # nothing is published anyway.
        updated = _update_non_terminal_run(
            session, job_name, values, notify=run.status != normalized_status
        )
        # Only the writer that actually finalized the run adds its outcome
        # line — never a late writer racing an already-terminal run.
        if updated and archived and normalized_status in TERMINAL_STATUSES:
            if termination_reason is None:
                capture_event(
                    session, run_id, build_outcome_notice(normalized_status), source="4-outcome:"
                )
                session.commit()
                logs, truncated = run_tail(session, run_id)

    if not updated:
        logger.debug("run.state_write_skipped", run_name=job_name, namespace=namespace)
        return
    if normalized_status in TERMINAL_STATUSES:
        logger.info(
            "run.finished",
            run_name=job_name,
            namespace=namespace,
            status=normalized_status,
            termination_reason=termination_reason,
            duration_s=values.get("duration_seconds"),
        )

    try:
        write_live_state(
            namespace, job_name, logs, normalized_status, log_source, truncated=truncated
        )
    except Exception as redis_err:  # noqa: BLE001
        logger.warning(
            "run.live_state_write_failed",
            run_name=job_name,
            namespace=namespace,
            step="state",
            error=str(redis_err),
        )

    # Capture host fact snapshots from the unscrubbed log, now that the status
    # write has landed. Best-effort — persist_host_facts swallows its own
    # failures so this can never disturb the run.
    if raw_logs_for_facts is not None:
        from tenant.services.host_facts import persist_host_facts

        persist_host_facts(namespace, run_id, job_name, raw_logs_for_facts)
        from tenant.services.run_results import persist_run_results

        persist_run_results(namespace, run_id, job_name, raw_logs_for_facts)
        if archived:
            persist_archived_facts(namespace, run_id, job_name)

    # Only the writer whose conditional UPDATE landed gets here (the others
    # returned above), so each run is announced once — after its results and
    # commit are stored, so the webhook payload carries them.
    if normalized_status in TERMINAL_STATUSES:
        from tenant.services.run_notifications import notify_run_finished

        notify_run_finished(namespace, job_name)
        from tenant.services.workflow_engine import on_run_finished

        on_run_finished(namespace, job_name)


def _compose_run_log(
    vpn_section: str,
    container_logs: str | None,
    event_lines: list[str],
    log_source: str,
) -> str:
    """Compose the persisted run log: [VPN sidecar][container logs][Cluster events:].

    Cluster-source observations already embed their own "Cluster events:" block
    (via _build_cluster_logs), so events are only appended for container-source
    logs. The "Cluster events:" header is the marker the frontend splits on.
    """
    body = container_logs or ""
    if event_lines and log_source == "container":
        body = f"{body.rstrip()}\n\nCluster events:\n" + "\n".join(event_lines)
    return live_tail(f"{vpn_section}{body}")[0]
