"""Alembic env.py for the ROOT (control-plane) database.

Thin stub — all logic lives in ``shared.database.migrations.env_support`` and is
parameterised by the scope's ``MigrationEnv``.
"""

from __future__ import annotations

from shared.database.migrations.config import root_migration_env
from shared.database.migrations.env_support import run

run(root_migration_env())
