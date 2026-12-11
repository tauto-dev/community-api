"""
Run Reconciler

Detects runs stuck in non-terminal state ("running"/"pending") that no
longer have a corresponding Kubernetes Job and marks them as failed.

One daemon thread per replica does all of it. It wakes every
RECONCILER_INTERVAL_SECONDS (default 60 s, jittered) and fails any run whose
elapsed time exceeds JOB_MAX_EXECUTION_TIME — a pure DB query, no K8s API
calls, so it is extremely cheap — and every RECONCILER_K8S_CHECK_INTERVAL_
SECONDS additionally verifies each non-terminal run against the cluster.

Its first tick is immediate, which is what reconciles runs left non-terminal by
a restart. That used to be a separate startup sweep called from the tenant
lifespan; it ran unlocked on *every* replica's boot and aborted startup when it
failed, so a transient cluster outage crash-looped the whole fleet.

Namespaces are claimed one advisory lock each, so replicas split the tenant
list instead of one replica sweeping all of it while the others skip the tick.

The cluster-checking pass also *adopts* the opposite case: a run whose Job is
still alive but whose monitoring replica died. Rather than let it drift to the
timeout cap and be failed despite succeeding, another replica re-attaches a
monitor (see `_adopt_if_unmonitored`).

Together these cover:
  - API restart while jobs were being monitored (thread lost)
  - Jobs deleted manually on the cluster
  - Kubernetes activeDeadlineSeconds / TTL controller cleanup
  - Any other scenario where the monitoring thread was interrupted
"""

import os
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event

from psycopg.errors import UndefinedTable
from sqlalchemy.exc import ProgrammingError

from shared.database import DatabaseManager
from shared.database.engine import ROOT_DB_NAME
from shared.database.locks import claim_each
from shared.database.session import session_scope
from shared.observability.logging import get_logger
from shared.sweeps import jittered_interval
from tenant.services import run_reconcile_pass
from tenant.services.run_timeout import get_job_timeout_seconds, get_run_queue_timeout_seconds

logger = get_logger(__name__)


RECONCILER_INTERVAL_SECONDS = int(os.getenv("RECONCILER_INTERVAL_SECONDS", "60"))


# How often the periodic guard also verifies against the cluster that the
# Kubernetes job for each non-terminal run still exists.
RECONCILER_K8S_CHECK_INTERVAL_SECONDS = int(
    os.getenv("RECONCILER_K8S_CHECK_INTERVAL_SECONDS", "300")
)


def _record_reconcile_completed() -> None:
    """Never raises — telemetry must not be able to break the reconciler.

    Per-namespace locking means a dead replica now costs only the namespaces it
    held, but it does not make the thread itself immortal: if this loop dies,
    nothing fails loudly and runs simply stop being reconciled. A stale gauge is
    the only signal that happened.
    """
    try:
        from shared.observability.metrics import gauge

        gauge(
            "tauto_last_run_reconcile_timestamp_seconds",
            "Unix timestamp of the last completed run-reconciler sweep",
            "s",
        ).set(time.time())
    except Exception:
        pass


def _discover_tenant_namespaces() -> list[str]:
    """Return all tenant namespace names from the root database.

    A root DB error propagates to the sweep loop, which logs it and skips the
    tick. Returning an empty list instead would let a sweep "complete" over
    nothing and keep its last-success gauge fresh while it does no work.
    The exception is first boot: the root API has not created the database or
    its tables yet, so there are no tenants.
    """
    from shared.models.Namespace import Namespace

    if not DatabaseManager.database_exists(ROOT_DB_NAME):
        return []

    try:
        with session_scope(ROOT_DB_NAME) as session:
            namespaces = session.query(Namespace).all()
            return [ns.name for ns in namespaces if ns.name != ROOT_DB_NAME]  # type: ignore[misc]
    except ProgrammingError as e:
        if isinstance(e.orig, UndefinedTable):
            return []
        raise


# ── 2. Periodic time-based guard ────────────────────────────────


_reconciler_executor: ThreadPoolExecutor | None = None


_reconciler_future: Future | None = None


_stop_event = Event()


def _periodic_time_guard() -> None:
    """Daemon thread that periodically fails runs stuck in a non-terminal state.

    Every RECONCILER_INTERVAL_SECONDS: pure DB time check (very cheap).
    Every RECONCILER_K8S_CHECK_INTERVAL_SECONDS: additionally verify that the
    Kubernetes job behind each non-terminal run still exists, so orphaned
    runs are failed within minutes instead of at the max-execution cap.

    Sweeps immediately, then waits. The first pass is what reconciles runs left
    non-terminal by a restart, so delaying it by a full interval would leave a
    crashed replica's runs hanging for no reason.

    Locking is **per namespace**, not per sweep. Every replica walks the tenant
    list every tick and works whichever namespaces it wins, so N replicas cover
    the fleet in roughly 1/N the time instead of one replica doing all of it
    while the rest idle. A replica dying mid-sweep costs only the namespaces it
    was holding, not the whole tick.

    ``last_k8s_check`` is process-local, so each replica paces cluster checks
    for whatever it happens to claim. That drifts between replicas, which is
    fine: the check is a backstop against orphaned jobs, not a schedule anyone
    depends on.
    """
    last_k8s_check = 0.0

    while not _stop_event.is_set():
        try:
            check_cluster = (
                time.monotonic() - last_k8s_check >= RECONCILER_K8S_CHECK_INTERVAL_SECONDS
            )
            if check_cluster:
                last_k8s_check = time.monotonic()

            now = datetime.now(UTC)
            # Read every tick so a deadline change takes effect on the next
            # sweep instead of needing a process restart.
            max_exec = get_job_timeout_seconds()
            queue_max = get_run_queue_timeout_seconds()
            for ns in claim_each(
                ROOT_DB_NAME, _discover_tenant_namespaces(), run_reconcile_pass._namespace_lock_name
            ):
                run_reconcile_pass.reconcile_namespace(
                    ns,
                    now=now,
                    max_exec=max_exec,
                    queue_max=queue_max,
                    check_cluster=check_cluster,
                )
            _record_reconcile_completed()
        except Exception as e:
            logger.error("run_reconciler.sweep_failed", error=e)

        if _stop_event.wait(jittered_interval(RECONCILER_INTERVAL_SECONDS)):
            break


def start_periodic_reconciler() -> None:
    """Start the background time-guard thread (idempotent)."""
    global _reconciler_executor, _reconciler_future

    if _reconciler_future and not _reconciler_future.done():
        return

    _stop_event.clear()
    _reconciler_executor = ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="tauto-run-reconciler",
    )
    _reconciler_future = _reconciler_executor.submit(_periodic_time_guard)
    logger.info(
        "run_reconciler.started",
        interval=RECONCILER_INTERVAL_SECONDS,
        max_exec=get_job_timeout_seconds(),
    )


def stop_periodic_reconciler() -> None:
    """Signal the reconciler thread to stop and shut down its executor."""
    global _reconciler_executor, _reconciler_future

    _stop_event.set()

    if _reconciler_future:
        _reconciler_future.result(timeout=10)
        _reconciler_future = None

    if _reconciler_executor:
        _reconciler_executor.shutdown(wait=True)
        _reconciler_executor = None
