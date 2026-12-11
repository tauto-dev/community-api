"""
Audit Retention

Deletes namespace audit events older than ``AUDIT_RETENTION_DAYS`` (default
365; ``0`` keeps them forever). One thread per replica wakes every
``AUDIT_RETENTION_INTERVAL_SECONDS`` (default 6 h, jittered) and claims tenant
namespaces one advisory lock each (``claim_each``), so replicas share the work.
A delete is idempotent: a namespace pruned twice in a row loses nothing more.
"""

import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

from sqlalchemy.orm import Session

from shared.database.engine import ROOT_DB_NAME
from shared.database.locks import claim_each
from shared.database.session import background_session_scope
from shared.env import env_int
from shared.observability.logging import get_logger
from shared.sweeps import jittered_interval
from tenant.models.AuditEvent import AuditEvent

logger = get_logger(__name__)

AUDIT_RETENTION_INTERVAL_SECONDS = env_int("AUDIT_RETENTION_INTERVAL_SECONDS", 6 * 3600)
# Rows per DELETE: keeps each statement's locks and WAL short on a big table.
_BATCH = 5000

_executor: ThreadPoolExecutor | None = None
_future: Future | None = None
_stop_event = Event()


def retention_days() -> int:
    return max(env_int("AUDIT_RETENTION_DAYS", 365), 0)


def prune_audit_events(session: Session, now: datetime, days: int) -> int:
    """Delete events older than *days* (none when *days* is 0); return how many."""
    if days <= 0:
        return 0
    cutoff = now - timedelta(days=days)
    deleted = 0
    while True:
        ids = [
            row.id
            for row in session.query(AuditEvent.id).filter(AuditEvent.at < cutoff).limit(_BATCH)
        ]
        if not ids:
            return deleted
        session.query(AuditEvent).filter(AuditEvent.id.in_(ids)).delete(synchronize_session=False)
        session.commit()
        deleted += len(ids)


def _record_sweep_completed() -> None:
    """Staleness gauge: a dead sweep thread fails silently otherwise."""
    try:
        from shared.observability.metrics import gauge

        gauge(
            "tauto_last_audit_retention_timestamp_seconds",
            "Unix timestamp of the last completed audit retention sweep",
            "s",
        ).set(time.time())
    except Exception:
        pass


def _sweep_loop() -> None:
    from tenant.services.run_reconciler import _discover_tenant_namespaces

    while not _stop_event.is_set():
        try:
            days = retention_days()
            now = datetime.now(UTC)
            claimed = failed = 0
            if days:
                namespaces = _discover_tenant_namespaces()
                for ns in claim_each(ROOT_DB_NAME, namespaces, lambda n: f"audit-retention:{n}"):
                    claimed += 1
                    try:
                        with background_session_scope(ns) as session:
                            deleted = prune_audit_events(session, now, days)
                        if deleted:
                            logger.info("audit.pruned", namespace=ns, deleted=deleted, days=days)
                    except Exception as e:
                        failed += 1
                        logger.error("audit_retention.namespace_failed", namespace=ns, error=e)
            # Not when every namespace failed: the staleness alert on this gauge
            # is the only signal that pruning has stopped.
            if not claimed or failed < claimed:
                _record_sweep_completed()
        except Exception as e:
            logger.error("audit_retention.failed", error=e)
        if _stop_event.wait(jittered_interval(AUDIT_RETENTION_INTERVAL_SECONDS)):
            break


def start_audit_retention() -> None:
    """Start the background retention thread (idempotent)."""
    global _executor, _future
    if _future and not _future.done():
        return
    _stop_event.clear()
    _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tauto-audit-retention")
    _future = _executor.submit(_sweep_loop)
    logger.info(
        "audit_retention.started",
        interval=AUDIT_RETENTION_INTERVAL_SECONDS,
        days=retention_days(),
    )


def stop_audit_retention() -> None:
    """Signal the retention thread to stop and shut down its executor."""
    global _executor, _future
    _stop_event.set()
    if _future:
        _future.result(timeout=10)
        _future = None
    if _executor:
        _executor.shutdown(wait=True)
        _executor = None
