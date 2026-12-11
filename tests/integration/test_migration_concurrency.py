"""Concurrent-startup behaviour of the auto-migration runtime (real Postgres).

The core question these cover: N replicas call ``auto_migrate_root()`` at the
same instant with a migration pending — exactly one runs it, the rest converge
without error and without downgrading anything.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command as alembic_command

from shared.database import DatabaseManager
from shared.database.engine import root_db_name
from shared.database.migrations import runtime
from shared.database.migrations.config import script_directory
from shared.database.migrations.introspection import current_revision, env_heads
from shared.database.migrations.managers import RootMigrationManager

pytestmark = pytest.mark.integration


@pytest.fixture
def _enable_auto_migrate(monkeypatch):
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("MIGRATION_LOCK_TIMEOUT", "30")
    monkeypatch.setenv("MIGRATION_LOCK_POLL_INTERVAL", "0.2")


def _current() -> str | None:
    return current_revision(DatabaseManager.get_engine(root_db_name()))


def test_concurrent_startup_runs_migration_once(
    root_test_database, _enable_auto_migrate, monkeypatch
):
    mgr = RootMigrationManager()
    cfg = mgr.get_config(root_db_name())
    head = list(env_heads(cfg))[0]
    prev = script_directory(cfg).get_revision(head).down_revision
    assert isinstance(prev, str), f"expected a linear chain, got down_revision={prev!r}"

    # One revision behind head, schema untouched.
    assert mgr.stamp(revision=prev)
    assert _current() == prev

    calls: list[str] = []
    guard = threading.Lock()

    def fake_upgrade(cfg, target):
        with guard:
            calls.append(target)
        time.sleep(0.5)  # simulate a slow migration
        alembic_command.stamp(cfg, "head")  # move the version pointer for real

    monkeypatch.setattr("alembic.command.upgrade", fake_upgrade)

    errors: list[BaseException] = []

    def worker(_):
        try:
            runtime.auto_migrate_root()
        except BaseException as e:  # noqa: BLE001 - recorded and asserted below
            errors.append(e)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(worker, range(4)))

    assert errors == [], f"replicas raised: {errors}"
    assert len(calls) == 1, f"migration ran {len(calls)}x, expected exactly 1"
    assert _current() == head


def test_fastpath_takes_no_lock_when_at_head(root_test_database, _enable_auto_migrate, monkeypatch):
    def explode(*a, **k):
        raise AssertionError("migration_lock entered while already at head")

    monkeypatch.setattr(runtime, "migration_lock", explode)
    runtime.auto_migrate_root()  # fixture leaves the DB at head → clean return


def test_diverged_chain_aborts_startup(root_test_database, _enable_auto_migrate, monkeypatch):
    monkeypatch.setattr(runtime, "migration_plan", lambda *a, **k: "diverged")
    with pytest.raises(RuntimeError):
        runtime.auto_migrate_root()
