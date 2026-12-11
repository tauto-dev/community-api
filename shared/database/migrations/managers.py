"""Root and tenant migration managers.

``RootMigrationManager`` targets the single control-plane database;
``TenantMigrationManager`` discovers and operates over the per-namespace
tenant databases.
"""

from __future__ import annotations

from psycopg.errors import UndefinedTable

from shared.database import DatabaseManager
from shared.database.config import extra_platform_databases
from shared.database.engine import root_db_name
from shared.observability.logging import get_logger

from .config import root_migration_env, tenant_migration_env
from .introspection import SYSTEM_DATABASES, discover_databases, partition_existing_databases
from .manager import DiagnosticIssue, MigrationManager

logger = get_logger(__name__)


class SingleDatabaseMigrationManager(MigrationManager):
    """A migration scope that owns exactly one database (``self.database``)."""

    database: str

    def validate_database(self) -> tuple[bool, str]:
        return DatabaseManager.validate_connection(self.database)

    def ensure_database(self) -> bool:
        if DatabaseManager.database_exists(self.database):
            return True
        try:
            DatabaseManager.create_database(self.database)
            return True
        except Exception as e:
            logger.error("managers.failed_create_database", database=self.database, error=e)
            return False

    def init(self) -> bool:
        if not self.ensure_database():
            return False
        return self.upgrade(self.database, "head")

    # Convenience overloads defaulting to the root DB name.
    def get_status(self, database: str | None = None) -> dict:  # type: ignore[override]
        return super().get_status(database or self.database)

    def upgrade(self, database: str | None = None, revision: str = "head") -> bool:  # type: ignore[override]
        return super().upgrade(database or self.database, revision)

    def upgrade_to_target(  # type: ignore[override]
        self, database: str | None = None, target: str = "head"
    ) -> tuple[bool, str]:
        return super().upgrade_to_target(database or self.database, target)

    def downgrade(self, database: str | None = None, revision: str = "-1") -> bool:  # type: ignore[override]
        return super().downgrade(database or self.database, revision)

    def stamp(
        self,
        database: str | None = None,
        revision: str = "head",  # type: ignore[override]
        purge: bool = False,
    ) -> bool:
        return super().stamp(database or self.database, revision, purge)

    def diagnose(self, database: str | None = None) -> list[DiagnosticIssue]:  # type: ignore[override]
        return super().diagnose(database or self.database)

    def get_pending(self, database: str | None = None) -> list[str]:  # type: ignore[override]
        return super().get_pending(database or self.database)


class RootMigrationManager(SingleDatabaseMigrationManager):
    """Manages the single control-plane database."""

    def __init__(self):
        super().__init__(root_migration_env())
        # Resolved per instance, not copied from the import-time constant: this
        # is the object that decides which database gets migrated, and the
        # integration suite redirects the variable after import.
        self.database = root_db_name()


class TenantMigrationManager(MigrationManager):
    """Manages per-namespace tenant databases."""

    def __init__(self):
        super().__init__(tenant_migration_env())

    def discover_tenants(self) -> list[str]:
        """Return tenant database names (namespace registry → database fallback)."""
        root_db = root_db_name()
        try:
            from shared.database.session import session_scope
            from shared.models.Namespace import Namespace

            if DatabaseManager.database_exists(root_db):
                with session_scope(root_db) as session:
                    # Query only the .name column to avoid depending on Root-API-only schema.
                    # Any schema additions to Namespace (e.g. lifecycle columns) won't break
                    # tenant discovery, which only needs the namespace name/database name.
                    names = session.query(Namespace.name).all()
                    return [name for (name,) in names if name and name != root_db]
        except Exception as e:
            # If root DB exists but query failed, that's a real problem worth warning about.
            # If the root API hasn't created the DB or its tables yet, it's a bootstrap
            # state (info level): compose starts the tenant first, on an empty root DB.
            unmigrated = isinstance(getattr(e, "orig", None), UndefinedTable)
            if not unmigrated and DatabaseManager.database_exists(root_db):
                logger.warning("managers.failed_read_namespace_registry_root", error=e)
            else:
                logger.info(
                    "Namespace registry not yet available (root DB not initialised); "
                    "falling back to raw database scan"
                )

        # Fallback: raw database scan, excluding root DB, other platform DBs, and system
        # databases. discover_databases() already drops the system ones, but
        # migrating `postgres` or a template is destructive enough that the
        # guard is stated here rather than inherited.
        return [
            db
            for db in discover_databases()
            if db not in (root_db, *extra_platform_databases()) and db not in SYSTEM_DATABASES
        ]

    def validate_database(self, database: str) -> tuple[bool, str]:
        return DatabaseManager.validate_connection(database)

    def ensure_database(self, database: str) -> bool:
        if DatabaseManager.database_exists(database):
            return True
        try:
            DatabaseManager.create_database(database)
            return True
        except Exception as e:
            logger.error("managers.failed_create_tenant_database", database=database, error=e)
            return False

    def init(self, database: str) -> bool:
        if not self.ensure_database(database):
            return False
        return self.upgrade(database, "head")

    def upgrade_all(self, revision: str = "head") -> dict[str, bool]:
        results: dict[str, bool] = {}
        tenants = self.discover_tenants()
        existing, missing = partition_existing_databases(tenants)
        for db in missing:
            logger.warning("managers.tenant_registered_but_database_missing", db=db)
            results[db] = False
        for db in existing:
            results[db] = self.upgrade(db, revision)
        return results

    def get_all_status(self) -> dict[str, dict]:
        return {db: self.get_status(db) for db in self.discover_tenants()}

    def diagnose_all(self) -> dict[str, list[DiagnosticIssue]]:
        """Run diagnostics on every discovered tenant database."""
        return {db: self.diagnose(db) for db in self.discover_tenants()}
