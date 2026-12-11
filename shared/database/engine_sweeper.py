"""Periodic eviction of idle per-tenant database engines.

Root, billing, and tenant APIs lazily create one engine (and its connection pool) per tenant
database it touches, cached for the lifetime of the process. Under horizontal
autoscaling that cache is one of two unbounded factors in total PostgreSQL
connection usage — ``replicas x engines_per_process x (pool_size +
max_overflow)`` — and pods live long enough to accumulate engines for tenants
they served once and will not serve again.

Each API lifespan runs this sweeper to reclaim engines unused for
``ENGINE_CACHE_TTL_SECONDS``. Eviction is purely process-local bookkeeping: an
evicted engine is recreated on the next request for that tenant, so there is
nothing to coordinate across replicas and no advisory lock is needed. Root and
billing databases are never evicted (see ``DatabaseManager.evict_idle``).
TTL limits idle retention, not the number of concurrently active tenants.

Disposal is safe while requests are in flight: SQLAlchemy's ``dispose()`` lets
already-checked-out connections finish and discards them on check-in.
"""

from __future__ import annotations

import os
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event

from shared.database.engine import DatabaseManager
from shared.observability.logging import get_logger

logger = get_logger(__name__)

ENGINE_CACHE_TTL_SECONDS = float(os.getenv("ENGINE_CACHE_TTL_SECONDS", "900"))
ENGINE_CACHE_SWEEP_INTERVAL_SECONDS = float(os.getenv("ENGINE_CACHE_SWEEP_INTERVAL_SECONDS", "120"))

_sweeper_executor: ThreadPoolExecutor | None = None
_sweeper_future: Future | None = None
_stop_event = Event()


def _sweep_loop() -> None:
    """Evict idle tenant engines until asked to stop."""
    while not _stop_event.is_set():
        _stop_event.wait(ENGINE_CACHE_SWEEP_INTERVAL_SECONDS)
        if _stop_event.is_set():
            break

        try:
            evicted = DatabaseManager.evict_idle(ENGINE_CACHE_TTL_SECONDS)
            if evicted:
                logger.info("db.engine_sweep.completed", evicted=evicted)
        except Exception as exc:
            logger.error("db.engine_sweep.failed", error=str(exc))


def start_engine_sweeper() -> None:
    """Start the background engine-eviction worker (idempotent)."""
    global _sweeper_executor, _sweeper_future

    if _sweeper_future and not _sweeper_future.done():
        return

    _stop_event.clear()
    _sweeper_executor = ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="tauto-engine-sweeper",
    )
    _sweeper_future = _sweeper_executor.submit(_sweep_loop)
    logger.info(
        "db.engine_sweep.started",
        interval_seconds=ENGINE_CACHE_SWEEP_INTERVAL_SECONDS,
        ttl_seconds=ENGINE_CACHE_TTL_SECONDS,
    )


def stop_engine_sweeper(wait: bool = False) -> None:
    """Signal the sweeper to stop and release its executor."""
    global _sweeper_executor, _sweeper_future

    _stop_event.set()
    if _sweeper_executor is not None:
        _sweeper_executor.shutdown(wait=wait)
        _sweeper_executor = None
    _sweeper_future = None
    logger.info("db.engine_sweep.stopped")
