"""Migration engine for Tauto APIs.

This package replaces the former ``shared/database/migrations.py`` module. The
public surface is preserved here so existing imports
(``from shared.database.migrations import TenantMigrationManager`` etc.) keep
working unchanged.

Architecture
────────────
- ``config``        — Alembic ``Config`` / ``MigrationEnv`` descriptors
- ``introspection`` — revision/db introspection + target/direction resolution
- ``drift``         — nullable-only drift filtering for autogenerate
- ``diff``          — schema-diff formatting for ``plan``/preview
- ``manager``       — base ``MigrationManager``
- ``managers``      — ``RootMigrationManager`` / ``TenantMigrationManager``
- ``runtime``       — startup auto-migration (advisory lock, upgrade-only)
"""

from __future__ import annotations

from .config import (
    MigrationEnv,
    make_alembic_config,
    root_migration_env,
    script_directory,
    tenant_migration_env,
)
from .diff import format_diffs
from .drift import (
    filter_drift_from_ops,
    is_nullable_only_change,
    make_process_revision_directives,
)
from .introspection import (
    SYSTEM_DATABASES,
    current_heads,
    current_revision,
    discover_databases,
    discover_mysql_databases,
    env_heads,
    is_at_head,
    migration_direction,
    migration_plan,
    partition_existing_databases,
    pending_revisions,
    resolve_target,
    revision_exists,
    schema_diffs,
)
from .manager import DiagnosticIssue, MigrationManager
from .managers import RootMigrationManager, TenantMigrationManager
from .runtime import (
    auto_migrate_root,
    auto_migrate_tenants,
    migration_lock,
)

__all__ = [
    "MigrationEnv",
    "make_alembic_config",
    "root_migration_env",
    "tenant_migration_env",
    "script_directory",
    "format_diffs",
    "filter_drift_from_ops",
    "is_nullable_only_change",
    "make_process_revision_directives",
    "SYSTEM_DATABASES",
    "current_heads",
    "current_revision",
    "discover_databases",
    "discover_mysql_databases",
    "env_heads",
    "is_at_head",
    "migration_direction",
    "migration_plan",
    "partition_existing_databases",
    "pending_revisions",
    "resolve_target",
    "revision_exists",
    "schema_diffs",
    "DiagnosticIssue",
    "MigrationManager",
    "RootMigrationManager",
    "TenantMigrationManager",
    "auto_migrate_root",
    "auto_migrate_tenants",
    "migration_lock",
]
