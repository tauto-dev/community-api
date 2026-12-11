"""Startup auto-migration runtime.

Driven from each app's ``lifespan``. Behaviour under N replicas booting at once:

1. **Fast-path (no lock).** Each replica cheaply compares the live revision to
   the target. If already there → return. If the chain has diverged / has
   multiple heads / the target is unreachable → raise, aborting startup (the
   schema is not the one the code expects and no automatic action is safe).
2. **Converging waiter.** Only a replica with real work pending contends for a
   PostgreSQL session-level advisory lock (one key per database). The winner
   migrates; the losers poll — re-running the fast-path each tick — and exit the
   instant the winner commits, without waiting for its ``pg_advisory_unlock``.
   They only raise if the absolute ``MIGRATION_LOCK_TIMEOUT`` cap is exceeded
   (a genuinely stuck migrator).
3. A hard crash of the migrating process frees its session lock automatically
   (PostgreSQL releases on backend termination), so a waiter then becomes the
   migrator on its next tick — no stale-lock recovery code needed.

Upgrade-only: a database *ahead* of the target on a linear chain is left
unchanged with a warning; downgrades go through the CLI.

# ponytail: per-database lock. The root / tenant / billing chains touch disjoint
# databases with disjoint alembic_version tables and no cross-DB DDL, so there
# is no ordering constraint between them and a global lock would only serialise
# independent work. Revisit only if a migration is ever added that spans DBs.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import text

from shared.database import DatabaseManager
from shared.database.locks import lock_key
from shared.observability.logging import get_logger

from .introspection import MigrationPlan, current_revision, migration_plan, resolve_target
from .managers import RootMigrationManager, TenantMigrationManager
from .settings import MigrationSettings

logger = get_logger(__name__)

_LOG_WAIT_EVERY = 15.0  # seconds between "still waiting" log lines


def _plan_for(mgr, database: str, target: str) -> tuple[MigrationPlan, str | None, str | None]:
    """Return ``(plan, current_rev, target_rev)`` for *database* — no lock taken."""
    engine = DatabaseManager.get_engine(database)
    cfg = mgr.get_config(database)
    plan = migration_plan(engine, cfg, target)
    return plan, current_revision(engine), resolve_target(cfg, target)


@contextmanager
def migration_lock(
    scope: str,
    database: str,
    key: int,
    settings: MigrationSettings,
    plan_check: Callable[[], MigrationPlan],
) -> Iterator[str]:
    """Coordinate one migrator across replicas.

    Yields ``"acquired"`` — the caller holds the lock and must migrate — or
    ``"resolved"`` — a peer finished while we waited, the caller must NOT migrate
    (treat like "already current"). Raises ``RuntimeError`` only if
    ``settings.lock_wait_timeout`` elapses without either outcome.
    """
    engine = DatabaseManager.get_lock_engine(database)
    conn = None
    acquired = False
    try:
        conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        deadline = time.monotonic() + settings.lock_wait_timeout
        last_log = 0.0
        while True:
            acquired = bool(
                conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar()
            )
            if acquired:
                yield "acquired"
                return

            if plan_check() == "current":
                logger.info("migration.lock_resolved_by_peer", scope=scope, database=database)
                yield "resolved"
                return

            now = time.monotonic()
            if now >= deadline:
                raise RuntimeError(
                    f"Waited {settings.lock_wait_timeout:.0f}s for the migration lock on "
                    f"'{database}' ({scope}); a migrator may be stuck"
                )
            if now - last_log >= _LOG_WAIT_EVERY:
                logger.info(
                    "migration.lock_wait",
                    scope=scope,
                    database=database,
                    elapsed_seconds=round(now - (deadline - settings.lock_wait_timeout), 1),
                )
                last_log = now
            time.sleep(settings.lock_poll_interval)
    finally:
        if conn is not None:
            if acquired:
                try:
                    conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
                except Exception:
                    pass
            conn.close()


def _converge(scope: str, mgr, database: str, settings: MigrationSettings) -> tuple[bool, str]:
    """Fast-path + locked migration for one database. Returns ``(ok, status)``.

    ``ok is False`` means the caller must abort startup.
    """
    target = settings.target
    plan, cur, tgt = _plan_for(mgr, database, target)
    logger.info(
        "migration.start",
        scope=scope,
        database=database,
        target=target,
        current=cur,
        plan=plan,
    )
    if plan == "current":
        logger.info("migration.fastpath_skip", scope=scope, database=database, current=cur)
        return True, "current"
    if plan == "diverged":
        return False, "diverged"

    key = lock_key(f"{scope}:{database}")
    started = time.monotonic()
    with migration_lock(
        scope, database, key, settings, lambda: _plan_for(mgr, database, target)[0]
    ) as outcome:
        if outcome == "resolved":
            return True, "current"
        ok, status = mgr.upgrade_to_target(database, target)

    after = current_revision(DatabaseManager.get_engine(database))
    logger.info(
        "migration.applied" if ok else "migration.failed",
        scope=scope,
        database=database,
        status=status,
        from_rev=cur,
        to_rev=after,
        target=tgt,
        duration_ms=round((time.monotonic() - started) * 1000),
    )
    return ok, status


def _skip_disabled(scope: str, settings: MigrationSettings) -> bool:
    if settings.auto_migrate:
        return False
    logger.info("migration.disabled", scope=scope)
    return True


def auto_migrate_root() -> None:
    """Converge the root database toward ``MIGRATION_TARGET`` on startup."""
    settings = MigrationSettings.from_env()
    if _skip_disabled("root", settings):
        return
    mgr = RootMigrationManager()
    if not mgr.ensure_database():
        raise RuntimeError("Failed to ensure root database exists")
    ok, status = _converge("root", mgr, mgr.database, settings)
    if not ok:
        raise RuntimeError(f"Root database migration failed (status={status}) — aborting startup")


def auto_migrate_tenants() -> None:
    """Converge every tenant database toward ``MIGRATION_TARGET`` on startup.

    Each tenant DB takes its own ``tenant:{db}`` lock, so *replicas* migrating
    different tenants run in parallel. Within one replica the tenants are walked
    **serially**: Alembic's ``command`` API drives the process-global
    ``alembic.context`` / ``op`` proxy (see ``migrations/*/env.py``), so two
    ``command.upgrade`` calls in flight at once in the same process corrupt that
    global and misapply migrations across databases.
    """
    settings = MigrationSettings.from_env()
    if _skip_disabled("tenant", settings):
        return

    mgr = TenantMigrationManager()
    tenants = mgr.discover_tenants()
    if not tenants:
        logger.info("migration.no_tenants")
        return
    logger.info("migration.tenants_discovered", count=len(tenants))

    def _one(db: str) -> tuple[str, bool, str]:
        if not DatabaseManager.database_exists(db):
            logger.error("migration.tenant_db_missing", database=db)
            return db, False, "missing"
        try:
            ok, status = _converge("tenant", mgr, db, settings)
        except Exception as e:  # noqa: BLE001 — one tenant's failure must not stop the sweep
            logger.error("migration.tenant_failed", database=db, error=str(e))
            return db, False, "error"
        return db, ok, status

    # ponytail: serial. If a large fleet ever makes boot-time convergence too
    # slow, run a subprocess per tenant (Alembic is safe across processes) —
    # never threads.
    results = [_one(db) for db in tenants]

    failures = [db for db, ok, _ in results if not ok]
    if failures:
        for db in failures:
            logger.error("migration.tenant_unconverged", database=db)
        raise RuntimeError(
            f"Tenant migration failed for {len(failures)} database(s) — aborting startup"
        )
    logger.info("migration.tenants_converged", count=len(results))
