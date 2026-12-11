"""Engine cache bounds and lock-engine isolation.

Two properties here are load-bearing under horizontal scaling and neither is
visible in ordinary single-request tests:

* Advisory-lock connections must not come from the request pool. If they do, a
  request holding a session connection while waiting for a lock connection can
  hold every pooled connection hostage — each waiting on a connection only
  another waiter could release.
* The per-tenant engine cache must be evictable. Total connections are
  ``replicas x engines_per_process x (pool_size + max_overflow)``; pods are
  long-lived, so without eviction a process accumulates a pool per tenant it
  ever served.
"""

import pytest
from sqlalchemy.pool import NullPool

from shared.database.config import register_platform_database
from shared.database.engine import ROOT_DB_NAME, DatabaseManager

pytestmark = pytest.mark.unit

TENANT = "tenant_evict_probe"


@pytest.fixture(autouse=True)
def _fake_engines(mocker):
    """Never open a real connection: hand back throwaway engines whose pool
    still reflects what the caller asked for."""
    created = []

    def _create_engine(_url, **kwargs):
        engine = mocker.MagicMock()
        # Record what was asked for rather than building a real pool (NullPool
        # needs a live creator); the pool class is the contract under test.
        engine.requested_poolclass = kwargs.get("poolclass")
        engine.dispose = mocker.MagicMock()
        created.append(engine)
        return engine

    for module in ("shared.database.engine_cache", "shared.database.engine"):
        mocker.patch(f"{module}.create_engine", side_effect=_create_engine)
    mocker.patch.object(DatabaseManager, "get_connection_url", return_value="postgresql://x/y")

    DatabaseManager._engines.clear()
    DatabaseManager._lock_engines.clear()
    DatabaseManager._last_used.clear()
    yield created
    DatabaseManager._engines.clear()
    DatabaseManager._lock_engines.clear()
    DatabaseManager._last_used.clear()


def test_lock_engine_is_not_the_request_engine():
    """The deadlock guard: sharing one engine here is what makes the pool
    deadlock possible."""
    request_engine = DatabaseManager.get_engine(TENANT)
    lock_engine = DatabaseManager.get_lock_engine(TENANT)

    assert lock_engine is not request_engine


def test_lock_engine_does_not_pool_connections():
    assert DatabaseManager.get_lock_engine(TENANT).requested_poolclass is NullPool
    assert DatabaseManager.get_engine(TENANT).requested_poolclass is not NullPool


def test_engine_is_cached_between_calls():
    assert DatabaseManager.get_engine(TENANT) is DatabaseManager.get_engine(TENANT)


def test_idle_tenant_engine_is_evicted_and_recreated():
    first = DatabaseManager.get_engine(TENANT)

    # ttl=0 makes every cached engine look idle.
    assert DatabaseManager.evict_idle(0) >= 1
    first.dispose.assert_called()

    assert DatabaseManager.get_engine(TENANT) is not first


def test_recently_used_engine_survives_eviction():
    engine = DatabaseManager.get_engine(TENANT)

    assert DatabaseManager.evict_idle(3600) == 0
    assert DatabaseManager.get_engine(TENANT) is engine


@pytest.mark.parametrize("database", [ROOT_DB_NAME, "tauto_registered"], ids=["root", "registered"])
def test_control_plane_engines_are_never_evicted(database):
    """Root and registered platform databases (billing in cloud) are touched by every
    request; evicting them would just churn connections."""
    register_platform_database("tauto_registered")
    engine = DatabaseManager.get_engine(database)

    DatabaseManager.evict_idle(0)

    assert DatabaseManager.get_engine(database) is engine


def test_a_sweep_session_does_not_keep_a_tenant_engine_alive(mocker):
    """The reconciler visits every tenant each minute. Through the request pool
    that refreshed every engine more often than the idle limit, so none was
    ever evicted and each replica kept a connection pool per tenant."""
    from shared.database.session import background_session_scope

    DatabaseManager.get_engine(TENANT)  # a request used this tenant once
    last_request = DatabaseManager._last_used[TENANT]
    mocker.patch("shared.database.engine_cache.time.monotonic", return_value=last_request + 500)

    with background_session_scope(TENANT) as session:
        assert session.get_bind() is DatabaseManager.get_lock_engine(TENANT)

    assert DatabaseManager._last_used[TENANT] == last_request
    mocker.patch("shared.database.engine_cache.time.monotonic", return_value=last_request + 1000)
    assert DatabaseManager.evict_idle(900) == 1
