"""Per-database engine, session and lock-engine caches.

``DatabaseManager`` (``shared.database.engine``) builds on this with the admin
operations (create/drop/inspect databases, connectivity checks).
"""

import sys
import threading
import time
from urllib.parse import quote

import sqlalchemy
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, scoped_session, sessionmaker
from sqlalchemy.pool import NullPool

from shared.database.config import (
    ADMIN_DB_NAME,
    DB_DISABLE_SERVER_PREPARE,
    DB_HOST,
    DB_MAX_OVERFLOW,
    DB_PASSWORD,
    DB_POOL_SIZE,
    DB_POOL_TIMEOUT,
    DB_PORT,
    DB_USER,
    extra_platform_databases,
    root_db_name,
)
from shared.observability.logging import get_logger

logger = get_logger(__name__)


def create_engine(*args, **kwargs) -> Engine:
    """``sqlalchemy.create_engine``, looked up at call time.

    SQLAlchemyInstrumentor patches the ``sqlalchemy`` module attribute when
    telemetry starts in the app lifespan — after this module is imported. An
    import-time ``from sqlalchemy import create_engine`` kept the unpatched
    function, so every engine built here had no SQL spans and no pool metrics.
    """
    return sqlalchemy.create_engine(*args, **kwargs)


# Guards every mutation of the engine/session caches below. Re-entrant because
# get_session() calls get_engine() while holding it.
_engine_cache_lock = threading.RLock()


class EngineCache:
    """Engines, session factories and lock engines, cached per database name."""

    _engines: dict[str, Engine] = {}
    _scoped_sessions: dict[str, scoped_session] = {}
    # Plain per-call session factories. These back request-scoped sessions and
    # are what new code should use; the scoped_ variant above is legacy.
    _sessionmakers: dict[str, sessionmaker] = {}
    # Separate, un-pooled engines used only to hold advisory locks — see get_lock_engine().
    _lock_engines: dict[str, Engine] = {}
    # One pooled engine for read-only catalog lookups against the admin
    # database. `database_exists` used to build and dispose an engine per call,
    # which measured 29.6ms — a full connect/auth/teardown for a single-row
    # pg_database query whose own execution is well under a millisecond. It is
    # called before every tenant read, so that overhead landed on every billing
    # request. Deliberately NOT `get_engine`, which calls `sys.exit()` on a
    # connection failure: an existence check must be able to answer "no".
    _admin_engine: Engine | None = None
    # database → time.monotonic() of the last get_engine()/get_session() call.
    _last_used: dict[str, float] = {}

    @classmethod
    def _connect_args(cls) -> dict:
        """Driver-level connect args shared by every engine we build."""
        return {"prepare_threshold": None} if DB_DISABLE_SERVER_PREPARE else {}

    @classmethod
    def get_connection_url(cls, database: str) -> str:
        # Quoted: a database name can come from a request (the SCIM namespace),
        # and an unquoted "?host=..." would redirect the connection, password
        # included, to another server.
        name = quote(database, safe="")
        return f"postgresql+psycopg://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{name}"

    @classmethod
    def get_admin_url(cls) -> str:
        """URL without database for admin operations (CREATE/DROP DATABASE)"""
        return f"postgresql+psycopg://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{ADMIN_DB_NAME}"

    @classmethod
    def get_engine(cls, database: str) -> Engine:
        """Get or create the pooled request engine for a specific database."""
        with _engine_cache_lock:
            cls._last_used[database] = time.monotonic()
            engine = cls._engines.get(database)
            if engine is None:
                try:
                    engine = create_engine(
                        cls.get_connection_url(database),
                        pool_pre_ping=True,
                        pool_recycle=3600,
                        pool_size=DB_POOL_SIZE,
                        max_overflow=DB_MAX_OVERFLOW,
                        pool_timeout=DB_POOL_TIMEOUT,
                        pool_use_lifo=True,
                        connect_args=cls._connect_args(),
                    )
                except OperationalError as e:
                    sys.exit(f"Database error for {database}: {e}")
                cls._engines[database] = engine
            return engine

    @classmethod
    def get_lock_engine(cls, database: str) -> Engine:
        """Get or create the dedicated, un-pooled engine used for advisory locks.

        Advisory-lock connections must never be borrowed from the request pool.
        A request that already holds a session connection *and* then needs a lock
        connection can exhaust the pool and deadlock: every pooled connection is
        held by a request that is itself blocked waiting for a lock connection
        that can never be freed, because freeing one requires a request to finish.

        ``NullPool`` connects per use and closes on release, so lock acquisition
        can never contend with request traffic. That is affordable here because
        lock connections are momentary and low-frequency (startup migrations,
        periodic sweeps), not per-request.

        It is also the natural bypass seam if a transaction-mode connection
        pooler is ever put in front of PostgreSQL — session-level advisory locks
        need a real backend session, so this engine would point straight at the
        database while the request engines keep going through the pooler.
        """
        with _engine_cache_lock:
            engine = cls._lock_engines.get(database)
            if engine is None:
                engine = create_engine(
                    cls.get_connection_url(database),
                    poolclass=NullPool,
                    connect_args=cls._connect_args(),
                )
                cls._lock_engines[database] = engine
            return engine

    @classmethod
    def get_session(cls, database: str) -> scoped_session:
        """Get scoped session for a specific database."""
        with _engine_cache_lock:
            cls._last_used[database] = time.monotonic()
            session = cls._scoped_sessions.get(database)
            if session is None:
                session = scoped_session(
                    sessionmaker(autocommit=False, autoflush=False, bind=cls.get_engine(database))
                )
                cls._scoped_sessions[database] = session
            return session

    @classmethod
    def get_sessionmaker(cls, database: str) -> sessionmaker:
        """Get or create the plain session factory for *database*.

        Unlike :meth:`get_session` this is not thread-scoped: each call to the
        returned factory yields an independent ``Session`` that the caller owns
        and closes. That is what request-scoped sessions need — see
        :meth:`create_session`.
        """
        with _engine_cache_lock:
            cls._last_used[database] = time.monotonic()
            factory = cls._sessionmakers.get(database)
            if factory is None:
                factory = sessionmaker(
                    autocommit=False, autoflush=False, bind=cls.get_engine(database)
                )
                cls._sessionmakers[database] = factory
            return factory

    @classmethod
    def create_session(cls, database: str) -> Session:
        """Create a new, independent ``Session`` bound to *database*.

        The caller owns it and must close it. Prefer this over
        :meth:`get_session` anywhere the lifetime is a request or a single
        operation: a thread-local session cannot be cleaned up reliably when
        the work spans more than one thread, which under FastAPI it does.
        """
        session = cls.get_sessionmaker(database)()
        session.info["database"] = database
        return session

    @classmethod
    def evict_idle(cls, ttl_seconds: float) -> int:
        """Dispose per-tenant engines idle for longer than *ttl_seconds*.

        The engine cache is unbounded and one entry pins up to
        (DB_POOL_SIZE + DB_MAX_OVERFLOW) connections, so a replica that has
        served every tenant once holds connections for all of them forever.
        Root and the other platform databases are never evicted — they are hot on every replica.

        Returns the number of databases evicted.
        """
        now = time.monotonic()
        protected = {root_db_name(), *extra_platform_databases()}
        with _engine_cache_lock:
            stale = [
                db
                for db, last_used in cls._last_used.items()
                if db not in protected and now - last_used > ttl_seconds
            ]
            for db in stale:
                cls._scoped_sessions.pop(db, None)
                cls._sessionmakers.pop(db, None)
                for cache in (cls._engines, cls._lock_engines):
                    engine = cache.pop(db, None)
                    if engine is not None:
                        engine.dispose()
                cls._last_used.pop(db, None)

        if stale:
            logger.info(
                "db.engines.evicted",
                databases=stale,
                count=len(stale),
                ttl_seconds=ttl_seconds,
            )
        return len(stale)

    @classmethod
    def dispose_engine(cls, database: str) -> None:
        """Dispose engines (request + lock) and remove from the caches."""
        with _engine_cache_lock:
            for cache in (cls._engines, cls._lock_engines):
                engine = cache.pop(database, None)
                if engine is not None:
                    engine.dispose()
            cls._scoped_sessions.pop(database, None)
            cls._sessionmakers.pop(database, None)
            cls._last_used.pop(database, None)
