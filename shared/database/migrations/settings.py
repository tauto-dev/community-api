"""Startup-migration configuration, read once from the environment.

Replaces the scattered ``os.getenv`` reads in ``runtime.py``. All values have a
safe default; a malformed numeric value falls back (and is logged) rather than
aborting startup.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from shared.env import env_flag, env_float, env_int


@dataclass(frozen=True)
class MigrationSettings:
    """Resolved knobs for the startup auto-migration path."""

    auto_migrate: bool
    target: str
    lock_wait_timeout: float
    lock_poll_interval: float
    # Currently unused: tenant convergence is serial within a process because the
    # Alembic command API is not safe to run concurrently (process-global
    # context/op proxy). Kept for a future subprocess-per-tenant runner.
    tenant_parallelism: int

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> MigrationSettings:
        env = environ if environ is not None else dict(os.environ)
        raw_target = (env.get("MIGRATION_TARGET", "head") or "head").strip()
        return cls(
            auto_migrate=env_flag("AUTO_MIGRATE", environ=env),
            target=raw_target or "head",
            # Absolute cap on how long a non-migrating replica waits for the
            # migrator before giving up. Must exceed your longest single
            # migration; the waiter no-ops out as soon as the migrator commits,
            # so a healthy long migration never trips this.
            lock_wait_timeout=env_float("MIGRATION_LOCK_TIMEOUT", 900.0, environ=env),
            lock_poll_interval=env_float("MIGRATION_LOCK_POLL_INTERVAL", 2.0, environ=env),
            tenant_parallelism=max(1, env_int("MIGRATION_TENANT_PARALLELISM", 4, environ=env)),
        )
