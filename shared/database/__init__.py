"""
Database package — engine/session management, transactional helpers,
SQLAlchemy serialization, and the Alembic migration engine.

The connection/session facade (``DatabaseManager``, ``get_db``, ``ROOT_DB_NAME``,
…) is re-exported here so callers can keep using ``from shared.database import``.
Heavier modules (``migrations``, ``session``, ``serializer``) are imported from
their submodules to keep this package import lightweight.
"""

from shared.database.engine import (
    ADMIN_DB_NAME,
    ROOT_DB_NAME,
    DatabaseManager,
    get_db,
    get_root_db,
    get_root_session,
    get_tenant_session,
    session_scope,
)

__all__ = [
    "ADMIN_DB_NAME",
    "ROOT_DB_NAME",
    "DatabaseManager",
    "get_db",
    "get_root_db",
    "get_root_session",
    "get_tenant_session",
    "session_scope",
]
