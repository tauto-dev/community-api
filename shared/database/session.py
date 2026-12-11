"""
Shared database utility decorators and context managers.
Compatible with FastAPI dependency injection.
"""

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy.orm import Session

from shared.database import DatabaseManager
from shared.database.engine import session_scope as _engine_session_scope


@contextmanager
def session_scope(database: str) -> Generator[Session, None, None]:
    """
    Provide a transactional scope around a series of operations.

    Thin wrapper over :func:`shared.database.engine.session_scope` so both
    import paths share one implementation.
    """
    with _engine_session_scope(database) as session:
        yield session


@contextmanager
def background_session_scope(database: str) -> Generator[Session, None, None]:
    """Session for periodic sweeps that visit every tenant database.

    Bound to the un-pooled engine: one connection for the block, closed on
    exit, and not counted as use by the engine cache. A sweep going through the
    request pool touched every tenant more often than the idle limit
    (``ENGINE_CACHE_TTL_SECONDS``), so no tenant engine was ever evicted and
    each replica kept a connection pool per tenant.
    """
    session = Session(bind=DatabaseManager.get_lock_engine(database), autoflush=False)
    session.info["database"] = database
    try:
        yield session
    finally:
        session.close()


def get_db_session(database: str) -> Generator[Session, None, None]:
    """
    FastAPI dependency function for database sessions.

    Yields a session owned by this request and closes it afterwards — never a
    thread-local one. FastAPI runs a sync dependency in a worker thread while
    an ``async def`` handler runs on the event loop, so a thread-scoped session
    would be created on one thread and cleaned up on another, leaking the
    handler's connection and carrying its identity map into later requests.

    Usage with FastAPI:
        def get_root_db():
            yield from get_db_session(ROOT_DB_NAME)

        @app.get("/items")
        def get_items(db: Session = Depends(get_root_db)):
            ...
    """
    session = DatabaseManager.create_session(database)
    try:
        yield session
    finally:
        session.close()
