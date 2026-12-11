"""Marking a run failed on the reconciler's behalf: terminal status, the reason,
and a notice appended to its log, without ever overwriting a finished run."""

from datetime import datetime

from sqlalchemy.orm import defer

from shared.database.session import session_scope
from shared.observability.logging import get_logger
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_log_archive import LIVE_LOG_BYTES, live_tail, run_tail
from tenant.services.run_state import persist_run_state
from tenant.services.run_termination import (
    TerminationReason,
)
from tenant.services.runner_types import RunTarget

logger = get_logger(__name__)


def _mark_run_failed(
    namespace: str,
    run_name: str,
    reason: str,
    finished_at: datetime | None = None,
    reason_code: TerminationReason | None = None,
) -> None:
    """Set a run to 'failed' with an explanatory message.

    `finished_at` lets timeout sweeps stamp the moment the run actually hit
    its deadline instead of the (possibly much later) reconciliation time —
    billing derives duration from it.

    The read below only gathers the log tail to append the reason to; the
    terminal decision belongs to `persist_run_state`, which writes it as a
    conditional UPDATE. A status read here would be stale by the time this
    commits, and could clobber a status another replica just finalized.
    """
    from shared.cache.client import get_redis
    from tenant.models.Run import Run
    from tenant.services.run_state import run_log_key
    from tenant.services.run_timeout import append_log_notice

    try:
        with session_scope(namespace) as session:
            run = session.query(Run).options(defer(Run.stackTrace)).filter_by(name=run_name).first()
            if run and not PlaybookRunner._is_terminal_status(run.status):
                existing_logs, _ = run_tail(session, run.id)
                try:
                    redis = get_redis()
                    cached_logs = redis.getrange(
                        run_log_key(namespace, run_name), -LIVE_LOG_BYTES, -1
                    )
                    if cached_logs:
                        existing_logs = cached_logs.decode("utf-8", errors="ignore")  # type: ignore[union-attr]
                except Exception:
                    pass
                full_log, _ = live_tail(append_log_notice(existing_logs, reason))
                target = RunTarget.of(run)
            else:
                return
    except Exception as e:
        logger.error(
            "run.force_fail_errored",
            run_name=run_name,
            namespace=namespace,
            error=str(e),
        )
        return

    persist_run_state(
        namespace,
        run_name,
        full_log,
        "failed",
        finished_at=finished_at,
        termination_reason=reason_code,
        preserve_logs=True,
    )

    logger.info(
        "run.force_failed",
        run_name=run_name,
        namespace=namespace,
        reason=reason,
        termination_reason=reason_code,
    )
    # The monitor's own cleanup never ran for a run the reconciler fails.
    PlaybookRunner()._cleanup_unless_monitored(run_name, namespace, target)
