"""
Root conftest — shared fixtures for all tests.

Provides:
- Mock database sessions (SQLite in-memory)
- Mock Redis client
- TestClient factories for root and tenant apps
- Authenticated user fixtures
- Model factories
"""

import os
from collections.abc import Iterator
from unittest.mock import MagicMock

import dotenv
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

# The apps load the untracked {root,tenant,billing}/dev.env at import. CI has
# no such files, so a test that leaned on a local dev.env value passed locally
# and failed on GitHub. Disable the loaders before any app module is imported
# (they bind `from dotenv import load_dotenv` at import time) so tests see the
# same environment everywhere.
dotenv.load_dotenv = lambda *args, **kwargs: False

# Set test environment variables before importing app modules
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-unit-tests-1234")
os.environ.setdefault("FERNET_SECRET_KEY", "auirMVw4RqC1dExZX2o3OGy2UMRMGUZLluVZbeVTZ20=")
os.environ.setdefault("INTERNAL_SHARED_SECRET", "test-internal-secret")
os.environ.setdefault("FRONTEND_URL", "http://localhost:3000")
os.environ.setdefault("DATABASE_HOST", "localhost")
os.environ.setdefault("DATABASE_PORT", "5432")
os.environ.setdefault("DATABASE_USER", "test")
os.environ.setdefault("DATABASE_PASSWORD", "test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("TAUTO_SERVICE", "root")
# Development is opt-in (shared.env.is_development); the suite runs as development.
os.environ.setdefault("DEPLOYMENT_ENV", "development")
# Unconditional, not setdefault: a developer's shell or billing/dev.env may hold a
# real key, and a test that forgets to patch the Stripe client must fail with the
# "Stripe is not configured" 503, never reach the Stripe API. The dev.env loaders
# use override=False, so this empty value wins.
os.environ["STRIPE_SECRET_KEY"] = ""


from shared.models.bases import RootBase, TenantBase  # noqa: E402 -- after the dotenv patch

# ── In-memory SQLite engines for unit tests ──────────────────────


@pytest.fixture
def root_engine():
    """Create an in-memory SQLite engine with root schema."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # Enable foreign key support in SQLite
    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    RootBase.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def tenant_engine():
    """Create an in-memory SQLite engine with tenant schema."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    # Register every tenant model: metadata only holds the ones already
    # imported, so a test file run alone would miss tables.
    import tenant.models  # noqa: F401

    TenantBase.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def root_db(root_engine) -> Iterator[Session]:
    """Provide a transactional root DB session that rolls back after each test."""
    TestSession = sessionmaker(bind=root_engine)
    session = TestSession()
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def tenant_db(tenant_engine) -> Iterator[Session]:
    """Provide a transactional tenant DB session that rolls back after each test."""
    TestSession = sessionmaker(bind=tenant_engine)
    session = TestSession()
    yield session
    session.rollback()
    session.close()


# ── Mock Redis ───────────────────────────────────────────────────


@pytest.fixture
def mock_redis():
    """In-memory dict-backed Redis mock."""
    redis = MagicMock()
    store = {}

    def _get(key):
        return store.get(key)

    def _set(key, value, *args, nx=False, xx=False, get=False, **kwargs):
        old = store.get(key)
        if nx and key in store:
            return old if get else None
        if xx and key not in store:
            return None
        store[key] = value
        return old if get else True

    def _delete(*keys):
        for k in keys:
            store.pop(k, None)
        return len(keys)

    def _exists(key):
        return 1 if key in store else 0

    def _register_script(script: str):
        """Stand-in for Redis Lua scripts.

        Not a Lua interpreter — it recognises the small set of scripts this
        codebase registers and runs the equivalent logic against ``store``.
        """
        body = " ".join(script.split())

        # Compare-and-delete (shared.security.otp): DEL iff the value matches.
        if 'GET", KEYS[1]) == ARGV[1]' in body and 'DEL", KEYS[1]' in body:

            def _compare_and_delete(keys=(), args=(), client=None):
                key, expected = keys[0], args[0]
                if key in store and store[key] == expected:
                    del store[key]
                    return 1
                return 0

            return MagicMock(side_effect=_compare_and_delete)

        # Versioned compare-and-set (billing.services.billing_service): write
        # the status and its version together, unless a newer version is
        # already cached. The version lives in its own key so the status key's
        # value format never changes.
        if "SETEX" in body and "KEYS[2]" in body:

            def _compare_and_set(keys=(), args=(), client=None):
                status_key, version_key = keys[0], keys[1]
                value, version = args[0], args[1]
                stored = store.get(version_key)
                if stored is not None and stored > version:
                    return 0
                store[status_key] = value
                store[version_key] = version
                return 1

            return MagicMock(side_effect=_compare_and_set)

        raise NotImplementedError(f"mock_redis has no stand-in for script: {body}")

    redis.get = MagicMock(side_effect=_get)
    redis.getdel = MagicMock(side_effect=lambda key: store.pop(key, None))
    redis.getrange = MagicMock(
        side_effect=lambda key, start, end: store.get(key, b"")[
            start : None if end == -1 else end + 1
        ]
    )
    redis.strlen = MagicMock(side_effect=lambda key: len(store.get(key, b"")))
    redis.set = MagicMock(side_effect=_set)
    redis.delete = MagicMock(side_effect=_delete)
    redis.exists = MagicMock(side_effect=_exists)
    redis.register_script = MagicMock(side_effect=_register_script)
    redis.setex = MagicMock(side_effect=lambda k, t, v: _set(k, v))
    redis.expire = MagicMock(return_value=True)

    def _incr(key):
        store[key] = int(store.get(key, 0)) + 1
        return store[key]

    redis.incr = MagicMock(side_effect=_incr)
    redis.ttl = MagicMock(return_value=60)
    redis.pipeline = MagicMock(return_value=redis)
    redis.execute = MagicMock(return_value=[])
    redis._store = store
    return redis


# ── JWT / Auth helpers ───────────────────────────────────────────


@pytest.fixture
def secret_key():
    return "test-secret-key-for-unit-tests-1234"


@pytest.fixture
def make_token(secret_key):
    """Factory to create JWT tokens for testing."""
    from shared.security.jwt import create_jwt_token

    def _make(user_id: int = 1, token_version: int = 0):
        token, exp_ms = create_jwt_token(user_id, secret_key, token_version)
        return token

    return _make


@pytest.fixture
def auth_headers(make_token):
    """Authorization headers with a valid JWT for user_id=1."""
    token = make_token(user_id=1)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def _no_run_notifications(monkeypatch):
    """Runs reaching a terminal status queue notifications on a thread that opens
    the tenant DB; unit tests record the calls instead of sending anything."""
    sent: list[tuple[str, str]] = []
    try:
        from tenant.services import run_notifications
    except ImportError:  # root/billing/admin-only test environments
        yield sent
        return
    monkeypatch.setattr(
        run_notifications, "notify_run_finished", lambda ns, run: sent.append((ns, run))
    )
    yield sent


@pytest.fixture(autouse=True)
def _hermetic_totp_replay_guard(mock_redis, monkeypatch):
    """Used TOTP codes go to a per-test store, never the dev Redis: otherwise a
    second run within 90 s would reject the codes the first one used."""
    monkeypatch.setattr("shared.security.totp.get_redis", lambda: mock_redis)


@pytest.fixture(autouse=True)
def _skip_cloud_only_in_community(request):
    if request.node.get_closest_marker("cloud_only") and os.getenv("TAUTO_EDITION") == "community":
        pytest.skip("cloud-edition behavior")


def pytest_collection_modifyitems(config, items):
    """Tests under a cloud/ directory exercise SaaS-only code a community export omits."""
    for item in items:
        # Relative to the repo root: a checkout under a dir named "cloud" must not mark every test.
        if "cloud" in item.path.relative_to(config.rootpath).parts:
            item.add_marker(pytest.mark.cloud_only)
