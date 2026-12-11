"""MigrationSettings.from_env — defaults, overrides, malformed-value fallback."""

from shared.database.migrations.settings import MigrationSettings


def test_defaults_when_env_empty():
    s = MigrationSettings.from_env({})
    assert s.auto_migrate is False
    assert s.target == "head"
    assert s.lock_wait_timeout == 900.0
    assert s.lock_poll_interval == 2.0
    assert s.tenant_parallelism == 4


def test_overrides_applied():
    s = MigrationSettings.from_env(
        {
            "AUTO_MIGRATE": "1",
            "MIGRATION_TARGET": "  abc123  ",
            "MIGRATION_LOCK_TIMEOUT": "1800",
            "MIGRATION_LOCK_POLL_INTERVAL": "0.5",
            "MIGRATION_TENANT_PARALLELISM": "8",
        }
    )
    assert s.auto_migrate is True
    assert s.target == "abc123"
    assert s.lock_wait_timeout == 1800.0
    assert s.lock_poll_interval == 0.5
    assert s.tenant_parallelism == 8


def test_malformed_numeric_falls_back_to_default():
    s = MigrationSettings.from_env({"MIGRATION_LOCK_TIMEOUT": "not-a-number"})
    assert s.lock_wait_timeout == 900.0


def test_tenant_parallelism_floored_at_one():
    s = MigrationSettings.from_env({"MIGRATION_TENANT_PARALLELISM": "0"})
    assert s.tenant_parallelism == 1


def test_empty_target_normalises_to_head():
    assert MigrationSettings.from_env({"MIGRATION_TARGET": "   "}).target == "head"
