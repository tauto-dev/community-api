"""
Shared database engine and session management.
Provides isolated session factories per database (root vs tenant).
Compatible with both sync and async FastAPI operations.

Settings live in ``shared.database.config`` and the engine/session caches in
``shared.database.engine_cache``; both are re-exported here, so existing
``from shared.database.engine import ...`` lines keep working.
"""

import os
import re
from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, scoped_session

from shared.database.config import (  # noqa: F401  (re-exported)
    ADMIN_DB_NAME,
    DB_DISABLE_SERVER_PREPARE,
    DB_HOST,
    DB_MAX_OVERFLOW,
    DB_PASSWORD,
    DB_POOL_SIZE,
    DB_POOL_TIMEOUT,
    DB_PORT,
    DB_USER,
    ROOT_DB_NAME,
    root_db_name,
)
from shared.database.engine_cache import (  # create_engine: call-time lookup, see there
    EngineCache,
    _engine_cache_lock,
    create_engine,
)
from shared.observability.logging import get_logger

logger = get_logger(__name__)


def _safe_identifier(name: str) -> str:
    """Allow only simple SQL identifiers for dynamic database names."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"Invalid database identifier: {name}")
    return name


class DatabaseManager(EngineCache):
    """
    Centralized database connection manager.
    Maintains engine and session pools for root and tenant databases.
    """

    @classmethod
    def create_database(cls, database: str, *, exist_ok: bool = True) -> None:
        """Create a database. ``exist_ok=False`` fails, atomically, if it already
        exists: provisioning must never adopt (then migrate or drop) another DB."""
        db_name = _safe_identifier(database)
        engine = create_engine(cls.get_admin_url(), isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            query = text("SELECT 1 FROM pg_database WHERE datname = :name")
            if not (exist_ok and conn.execute(query, {"name": db_name}).fetchone()):
                conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        engine.dispose()

    @classmethod
    def drop_database(cls, database: str) -> None:
        """Drop an existing database."""
        db_name = _safe_identifier(database)
        cls.dispose_engine(database)
        engine = create_engine(cls.get_admin_url(), isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": db_name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
        engine.dispose()

    @classmethod
    def list_databases(cls) -> list[str]:
        """List database/schema names visible to the configured DB user."""
        engine = create_engine(cls.get_admin_url())
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    text("SELECT datname FROM pg_database WHERE datistemplate = false")
                )
                return [row[0] for row in rows]
        finally:
            engine.dispose()

    @classmethod
    def get_admin_engine(cls) -> Engine:
        """Pooled engine for read-only catalog queries on the admin database.

        Connects to ADMIN_DB_NAME (``postgres``), never to a tenant database,
        so holding pooled connections here cannot block a ``DROP DATABASE`` on
        a tenant — that only fails on connections to the database being
        dropped. CREATE/DROP keep their own short-lived AUTOCOMMIT engines.
        """
        with _engine_cache_lock:
            if cls._admin_engine is None:
                cls._admin_engine = create_engine(
                    cls.get_admin_url(),
                    pool_pre_ping=True,
                    pool_recycle=3600,
                    pool_size=2,
                    max_overflow=2,
                    pool_timeout=DB_POOL_TIMEOUT,
                )
            return cls._admin_engine

    @classmethod
    def database_exists(cls, database: str) -> bool:
        """Return True if a database/schema exists.

        Uses the pooled admin engine rather than building one per call: this
        runs ahead of every tenant read, and the connect/teardown cost dwarfed
        the query itself. `pool_pre_ping` covers connections dropped by a
        database restart.
        """
        with cls.get_admin_engine().connect() as conn:
            row = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name LIMIT 1"),
                {"name": database},
            ).fetchone()
            return row is not None

    @classmethod
    def list_tables(cls, database: str) -> list[str]:
        """List table names for a given database/schema."""
        engine = create_engine(cls.get_connection_url(database))
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_catalog = :db "
                        "AND table_schema = 'public' "
                        "AND table_type = 'BASE TABLE'"
                    ),
                    {"db": database},
                )
                return [row[0] for row in rows]
        finally:
            engine.dispose()

    @classmethod
    def validate_connection(cls, database: str | None = None, timeout: int = 5) -> tuple[bool, str]:
        """
        Validate database connection before starting the server.

        Args:
            database: Specific database to check, or None for server-level check
            timeout: Connection timeout in seconds

        Returns:
            Tuple of (success: bool, message: str)
        """
        from sqlalchemy import create_engine, text
        from sqlalchemy.exc import OperationalError, ProgrammingError

        try:
            # Build connection URL
            url = cls.get_connection_url(database) if database else cls.get_admin_url()

            # Create engine with timeout
            engine = create_engine(
                url, connect_args={"connect_timeout": timeout}, pool_pre_ping=True
            )

            # Test connection
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))

            engine.dispose()

            if database:
                return True, f"Database '{database}' connection OK"
            return True, "PostgreSQL server connection OK"

        except OperationalError as e:
            orig = getattr(e, "orig", None)
            if orig:
                err_code = orig.args[0] if hasattr(orig, "args") and orig.args else None
                err_msg = (
                    str(orig.args[1]) if hasattr(orig, "args") and len(orig.args) > 1 else str(orig)
                )
            else:
                err_code = None
                err_msg = str(e)

            lowered = err_msg.lower()
            if "connection refused" in lowered or "could not connect to server" in lowered:
                return (
                    False,
                    f"Cannot connect to PostgreSQL at {DB_HOST}:{DB_PORT} - Is PostgreSQL running?",
                )
            if "password authentication failed" in lowered:
                return False, f"Access denied for user '{DB_USER}' - Check DB_USER and DB_PASSWORD"
            if "does not exist" in lowered and database:
                return False, f"Database '{database}' does not exist - Run migrations first"
            return False, f"Database connection failed (code {err_code}): {err_msg}"

        except ProgrammingError as e:
            return False, f"Database error: {e}"
        except Exception as e:
            return False, f"Unexpected error: {type(e).__name__}: {e}"

    @classmethod
    def require_connection(cls, database: str | None = None, timeout: int = 5) -> str:
        """Validate DB connection or kill the process immediately. Never returns on failure."""
        success, message = cls.validate_connection(database, timeout)
        if not success:
            logger.critical("engine.database_validation_failed", message=message)
            os._exit(1)
        return message


def get_root_session() -> scoped_session:
    """Convenience function for root database session."""
    return DatabaseManager.get_session(ROOT_DB_NAME)


def get_tenant_session(tenant: str) -> scoped_session:
    """Convenience function for tenant database session."""
    return DatabaseManager.get_session(tenant)


# FastAPI dependency functions
def get_db(database: str) -> Generator[Session, None, None]:
    """
    FastAPI dependency to provide a database session.

    Yields a session owned by this request and closes it afterwards. It is
    deliberately *not* a ``scoped_session``: FastAPI runs a sync dependency in
    a worker thread while an ``async def`` handler runs on the event loop, so a
    thread-local session materialises on one thread and is removed on another.
    The handler's session then never gets cleaned up — it keeps a connection
    with an open transaction and carries its identity map into every later
    request that lands on that thread.

    Usage:
        @app.get("/items")
        def get_items(db: Session = Depends(lambda: get_db(ROOT_DB_NAME))):
            ...
    """
    session = DatabaseManager.create_session(database)
    try:
        yield session
    finally:
        session.close()


def get_root_db() -> Generator[Session, None, None]:
    """FastAPI dependency for root database session."""
    yield from get_db(ROOT_DB_NAME)


@contextmanager
def session_scope(database: str) -> Generator[Session, None, None]:
    """
    Context manager for database sessions.
    Provides a transactional scope around operations.

    The session belongs to this block and is closed on exit, so nothing is
    carried over to whatever runs next on the same thread.
    """
    session = DatabaseManager.create_session(database)
    try:
        yield session
    finally:
        session.close()
