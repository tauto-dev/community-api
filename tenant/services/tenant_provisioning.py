"""Creating a tenant database, for root's namespace creation
(POST /internal/v1/tenant/provision/{namespace}, tenant/routes/internal.py).

It lives here because the tenant schema (models, migrations/tenant) is tenant
code, and root does not ship the tenant package.
"""

from __future__ import annotations

from psycopg.errors import DuplicateDatabase
from sqlalchemy.exc import ProgrammingError

from shared.database import DatabaseManager
from shared.database.migrations import TenantMigrationManager
from shared.observability.logging import get_logger

logger = get_logger(__name__)


class DatabaseExists(Exception):
    """A database with this name already exists; it was not touched."""


def provision_tenant_database(name: str) -> None:
    """Create a brand-new database and run all tenant migrations.

    Raises DatabaseExists if the database already exists: provisioning never
    adopts (then migrates or drops) another database. On a migration failure the
    database this call just created is dropped again.
    """
    try:
        DatabaseManager.create_database(name, exist_ok=False)
    except ProgrammingError as exc:
        if isinstance(exc.orig, DuplicateDatabase):
            raise DatabaseExists(name) from exc
        raise
    try:
        TenantMigrationManager().upgrade(name, "head")
    except Exception:
        try:
            DatabaseManager.drop_database(name)
        except Exception:
            logger.exception("tenant_provisioning.drop_after_failed_migration", name=name)
        raise
