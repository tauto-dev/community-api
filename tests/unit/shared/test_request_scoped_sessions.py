"""Request-scoped database sessions.

FastAPI runs a sync generator dependency in a worker thread, but an
``async def`` handler runs on the event loop — two different threads. A
``scoped_session`` keyed on the thread therefore materialises one Session for
the handler and removes a *different* one at teardown, so the handler's session
is never released: it holds a connection with an open transaction and carries
its identity map into whatever request next runs on that thread. In a
multi-tenant API that is both a connection leak and cross-request state.

These tests pin the fix: each dependency hands out a session owned by the
request and closes it, with no thread affinity anywhere.
"""

import threading

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, scoped_session

from shared.database import session_scope
from shared.database.engine import DatabaseManager, get_db
from shared.database.session import get_db_session
from shared.security.auth import get_root_db_session

pytestmark = pytest.mark.unit

DB = "req_scope_probe"

DEPENDENCIES = [
    (lambda: get_db(DB), "engine.get_db"),
    (lambda: get_db_session(DB), "session.get_db_session"),
    (get_root_db_session, "auth.get_root_db_session"),
]
DEP_PARAMS = [d for d, _ in DEPENDENCIES]
DEP_IDS = [i for _, i in DEPENDENCIES]


@pytest.fixture(autouse=True)
def _sqlite_sessions(mocker):
    """Bind every database name to a throwaway in-memory SQLite engine."""
    from sqlalchemy import create_engine as real_create_engine
    from sqlalchemy.pool import StaticPool

    # check_same_thread/StaticPool make SQLite tolerate the cross-thread use
    # that psycopg allows natively — without them the harness, not the code
    # under test, would fail the teardown-on-another-thread case.
    engine = real_create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    mocker.patch.object(DatabaseManager, "get_engine", return_value=engine)
    DatabaseManager._sessionmakers.clear()
    yield
    DatabaseManager._sessionmakers.clear()


def _drain(dependency):
    """Run a FastAPI-style generator dependency to completion, as the framework
    does, and hand back the session it yielded."""
    gen = dependency()
    session = next(gen)
    next(gen, None)
    return session


@pytest.mark.parametrize("dependency", DEP_PARAMS, ids=DEP_IDS)
def test_dependency_yields_a_real_session_not_a_thread_local_registry(dependency):
    """A ``scoped_session`` registry proxies to whichever thread asks, which is
    exactly what made teardown unreliable."""
    gen = dependency()
    session = next(gen)
    try:
        assert isinstance(session, Session)
        assert not isinstance(session, scoped_session)
    finally:
        next(gen, None)


@pytest.mark.parametrize("dependency", DEP_PARAMS, ids=DEP_IDS)
def test_session_is_closed_after_the_request(dependency):
    session = _drain(dependency)

    # A closed Session has released its connection back to the pool, and its
    # identity map with it, so nothing leaks into the next request.
    assert list(session.identity_map.values()) == []


def test_each_request_gets_its_own_session():
    """Two requests must never share a session, or one can observe objects the
    other cached."""
    first = _drain(lambda: get_db(DB))
    second = _drain(lambda: get_db(DB))

    assert first is not second


def test_teardown_on_another_thread_still_closes_the_session():
    """The async-route case: the handler touches the session on the event loop
    while the dependency's finally runs in the threadpool. With a thread-local
    session the wrong one was removed and the real one leaked."""
    gen = get_db(DB)
    session = next(gen)
    session.execute(text("SELECT 1"))  # use it, as a handler would

    finished = threading.Event()

    def close_elsewhere():
        next(gen, None)
        finished.set()

    worker = threading.Thread(target=close_elsewhere)
    worker.start()
    worker.join()

    assert finished.is_set()
    assert list(session.identity_map.values()) == []


def test_session_scope_closes_its_session():
    with session_scope(DB) as session:
        assert isinstance(session, Session)

    assert list(session.identity_map.values()) == []
