"""Alembic env.py for the TENANT (per-namespace) databases.

Thin stub — all logic lives in ``shared.database.migrations.env_support`` and is
parameterised by the scope's ``MigrationEnv``.
"""

from __future__ import annotations

from shared.database.migrations.config import tenant_migration_env
from shared.database.migrations.env_support import run

run(tenant_migration_env())
