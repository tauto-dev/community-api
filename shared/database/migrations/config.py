"""Alembic configuration and migration-environment descriptors.

Holds the script-location/metadata descriptor for each migration scope (root
vs tenant) and the helpers that build a programmatic Alembic ``Config`` without
depending on an ``alembic.ini`` file at runtime.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.schema import MetaData

from shared.database.engine import root_db_name


@dataclass(frozen=True)
class MigrationEnv:
    """Holds the script-location and target metadata for a migration scope."""

    name: str
    script_location: str
    metadata: MetaData
    # Fallback database name used by ``env_support.get_url`` when the caller did
    # not set ``sqlalchemy.url`` (root has one; tenant does not, since
    # its database name is only ever supplied per-invocation).
    default_db_name: str | None = None


def _api_root_dir() -> str:
    # this file: shared/database/migrations/config.py → four levels up = the repo root
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))


def root_migration_env() -> MigrationEnv:
    from root.models import Base, import_models

    import_models()
    return MigrationEnv(
        name="root",
        script_location=os.path.join(_api_root_dir(), "migrations", "root"),
        metadata=Base.metadata,
        default_db_name=root_db_name(),
    )


def tenant_migration_env() -> MigrationEnv:
    from tenant.models import Base, get_all_models

    get_all_models()
    return MigrationEnv(
        name="tenant",
        script_location=os.path.join(_api_root_dir(), "migrations", "tenant"),
        metadata=Base.metadata,
    )


def make_alembic_config(env: MigrationEnv, database_url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", env.script_location)
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def script_directory(cfg: Config) -> ScriptDirectory:
    return ScriptDirectory.from_config(cfg)
