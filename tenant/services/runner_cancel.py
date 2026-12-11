"""Stopping a run from the dashboard."""

from datetime import UTC, datetime

from sqlalchemy import func
from structlog.contextvars import bind_contextvars, unbind_contextvars

from shared.cache.client import get_redis
from shared.database.session import session_scope
from shared.observability.logging import get_logger
from tenant.services.monitor_admission import admitted_cleanup, capacity_error
from tenant.services.run_log_archive import LIVE_LOG_BYTES, has_archive, live_tail, run_tail
from tenant.services.run_log_capture import capture_event
from tenant.services.run_log_parsing import _completion_metadata
from tenant.services.run_state import _update_non_terminal_run, run_log_key
from tenant.services.run_termination import TerminationReason, build_termination_notice
from tenant.services.run_timeout import append_log_notice
from tenant.services.runner_types import JobResult, RunnerBase, RunTarget

logger = get_logger(__name__)


class CancelMixin(RunnerBase):
    @admitted_cleanup
    def cancel(self, job_name: str, namespace: str) -> JobResult:
        """Stop a running job and clean up resources.

        The status write happens synchronously so the run reads "cancelled"
        the moment the request returns — only cluster cleanup is deferred.
        The monitor thread also deletes the job resources when it observes
        the terminal status, so cleanup is covered even if the executor
        queue is busy.
        """
        from sqlalchemy.orm import defer

        from tenant.models.Run import Run

        stop_notice = build_termination_notice(
            TerminationReason.USER_CANCELLED, "Run cancelled from the dashboard."
        )
        cancelled = False
        target = RunTarget()
        logger.info("run.cancel_requested", run_name=job_name, namespace=namespace)

        with session_scope(namespace) as session:
            run = session.query(Run).options(defer(Run.stackTrace)).filter_by(name=job_name).first()
            if run:
                target = RunTarget.of(run)
                previous, _ = run_tail(session, run.id)
                db_logs, _ = live_tail(append_log_notice(previous, stop_notice))
                values: dict = {
                    "status": "cancelled",
                    "termination_reason": str(TerminationReason.USER_CANCELLED),
                }
                if has_archive(session, run.id):
                    capture_event(session, run.id, stop_notice, source="3-notice:")
                else:
                    values["stackTrace"] = func.coalesce(Run.stackTrace, "") + "\n\n" + stop_notice
                values.update(_completion_metadata(run, datetime.now(UTC), db_logs))
                cancelled = bool(_update_non_terminal_run(session, job_name, values))
        if cancelled:
            logger.info(
                "run.finished",
                run_name=job_name,
                namespace=namespace,
                status="cancelled",
                termination_reason=TerminationReason.USER_CANCELLED,
                duration_s=values.get("duration_seconds"),
            )
            from tenant.services.run_notifications import notify_run_finished

            notify_run_finished(namespace, job_name)

        # A run that finished between the read and the write keeps its real
        # outcome — and its final logs in Redis. Cleanup still runs: whoever
        # finalized it may have been a reconciler with no cluster access.
        if cancelled:
            try:
                redis = get_redis()
                existing = redis.getrange(run_log_key(namespace, job_name), -LIVE_LOG_BYTES, -1)
                live_logs, _ = live_tail(
                    append_log_notice(
                        existing.decode("utf-8", errors="ignore") if existing else db_logs,  # type: ignore[union-attr]
                        stop_notice,
                    )
                )
                self._write_live_state(namespace, job_name, live_logs, "cancelled", "db")
            except Exception as redis_err:  # noqa: BLE001
                logger.warning(
                    "run.live_state_write_failed",
                    run_name=job_name,
                    namespace=namespace,
                    step="cancel",
                    error=str(redis_err),
                )
        else:
            logger.info("run.cancel_ignored", run_name=job_name, namespace=namespace)

        def _do_cleanup():
            bind_contextvars(run_name=job_name, namespace=namespace)
            try:
                # The live monitor sees the cancel and cleans up itself; this
                # covers runs with no monitor left (e.g. after a restart).
                self._cleanup_unless_monitored(job_name, namespace, target)
            finally:
                unbind_contextvars("run_name", "namespace")

        try:
            # admitted_cleanup (monitor_admission.py) always sets this before
            # calling the wrapped method — guaranteed non-None here.
            assert self._cleanup_reservation is not None
            self._cleanup_reservation.submit(_do_cleanup)
        except RuntimeError as exc:
            raise capacity_error("cleanup") from exc

        return JobResult("Job stop initiated", 202, run_name=job_name, status="cancelled")
