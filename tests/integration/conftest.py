import os
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker


def _first_env(*names: str, default: str, ignored: tuple[str, ...] = ()) -> str:
    ignored_values = {value for value in ignored if value}
    for name in names:
        value = os.getenv(name)
        if value and value not in ignored_values:
            return value
    return default


_DATABASE_HOST = _first_env("DB_HOST", "DATABASE_HOST", default="127.0.0.1")
_DATABASE_PORT = _first_env("DB_PORT", "DATABASE_PORT", default="5432")
_DATABASE_USER = _first_env(
    "DB_USER",
    "DATABASE_USER",
    default="root",
    ignored=("test",),
)
_DATABASE_PASSWORD = _first_env(
    "DB_PASSWORD",
    "DATABASE_PASSWORD",
    default="mysecretpassword",
    ignored=("test",),
)
_ADMIN_DB_NAME = _first_env("ADMIN_DB_NAME", "DATABASE_ADMIN_DB", default="postgres")
_REDIS_URL = _first_env("REDIS_URL", default="redis://127.0.0.1:6379/0")
_ROOT_DB_BASENAME = _first_env("ROOT_DB_NAME", default="tauto")
_TEST_ROOT_DB_NAME = _first_env(
    "ROOT_TEST_DB_NAME",
    default=f"{_ROOT_DB_BASENAME}_integration_{uuid4().hex[:8]}",
)

os.environ["TAUTO_SERVICE"] = "root"
os.environ["DB_HOST"] = _DATABASE_HOST
os.environ["DB_PORT"] = _DATABASE_PORT
os.environ["DB_USER"] = _DATABASE_USER
os.environ["DB_PASSWORD"] = _DATABASE_PASSWORD
os.environ.setdefault("DATABASE_HOST", _DATABASE_HOST)
os.environ.setdefault("DATABASE_PORT", _DATABASE_PORT)
os.environ.setdefault("DATABASE_USER", _DATABASE_USER)
os.environ.setdefault("DATABASE_PASSWORD", _DATABASE_PASSWORD)
os.environ.setdefault("ADMIN_DB_NAME", _ADMIN_DB_NAME)
os.environ["ROOT_DB_NAME"] = _TEST_ROOT_DB_NAME
os.environ.setdefault("REDIS_URL", _REDIS_URL)
os.environ.setdefault("SECRET_KEY", "integration-secret-key-for-tauto")
os.environ.setdefault("FERNET_SECRET_KEY", "H-fKmBEomKRl3LRJdQJ7mY9X2kZ-w6sbuN9NaMpEM-w=")
os.environ.setdefault("INTERNAL_SHARED_SECRET", "integration-internal-secret")
os.environ.setdefault("FRONTEND_URL", "http://localhost:3000")
# Root refuses to start without it (root/services/peer_services.py). Tests
# serve its calls in-process (test_namespace_lifecycle.py's tenant_api), so
# this address is never dialled.
os.environ["TENANT_API_URL"] = "http://tenant.invalid"
os.environ.setdefault("AUTO_MIGRATE", "false")
os.environ.setdefault("METRICS_ENABLED", "false")
os.environ.setdefault("OTP_AUTH_ENABLED", "false")


def _redirect_root_database_to_the_test_database() -> None:
    """Point every code path at the throwaway database, then prove it worked.

    Setting ``ROOT_DB_NAME`` above is not enough on its own. ``shared/database/
    engine.py`` reads that variable into a module constant at *import* time, and
    ``tests/conftest.py`` imports ``shared.database`` before this file runs — so
    the assignment landed too late and the constant still named the developer's
    real root database. This suite creates namespaces, deletes them and drops
    tenant databases, so that was a data-loss bug, not a cosmetic one.

    Rebinding the already-imported constant is unusual, and deliberate: it is
    the only way to redirect code that captured the value before we got here.

    The assertion is the part that matters. If this redirection ever stops
    working, the session aborts instead of migrating and mutating real data.
    """
    import shared.database as shared_database
    import shared.database.engine as engine_module

    engine_module.ROOT_DB_NAME = _TEST_ROOT_DB_NAME
    shared_database.ROOT_DB_NAME = _TEST_ROOT_DB_NAME

    from shared.database.migrations import RootMigrationManager

    resolved = engine_module.root_db_name()
    migrated = RootMigrationManager().database
    if {resolved, engine_module.ROOT_DB_NAME, migrated} != {_TEST_ROOT_DB_NAME}:
        pytest.exit(
            "Refusing to run the integration suite: the root database resolves to "
            f"'{resolved}' (constant: '{engine_module.ROOT_DB_NAME}', migration "
            f"manager: '{migrated}') instead of the "
            f"throwaway '{_TEST_ROOT_DB_NAME}'. These tests create and DROP databases — "
            "running them against a real one would destroy data.",
            returncode=2,
        )


_redirect_root_database_to_the_test_database()


def _require_available_services() -> None:
    from shared.database import DatabaseManager

    ok, message = DatabaseManager.validate_connection(timeout=1)
    if not ok:
        pytest.skip(f"integration services unavailable: {message}")

    redis_client = Redis.from_url(
        os.environ["REDIS_URL"],
        socket_connect_timeout=1,
        socket_timeout=1,
        decode_responses=False,
    )
    try:
        redis_client.ping()
    except RedisError as exc:
        pytest.skip(f"integration services unavailable: Redis is not reachable ({exc})")
    finally:
        redis_client.close()


@pytest.fixture(autouse=True)
def require_services():
    _require_available_services()


@pytest.fixture(scope="session")
def root_test_database():
    _require_available_services()
    admin_url = (
        f"postgresql+psycopg://{_DATABASE_USER}:{_DATABASE_PASSWORD}"
        f"@{_DATABASE_HOST}:{_DATABASE_PORT}/{_ADMIN_DB_NAME}"
    )
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)

    from shared.database import DatabaseManager
    from shared.database.migrations import RootMigrationManager

    try:
        with admin_engine.connect() as connection:
            exists = connection.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": _TEST_ROOT_DB_NAME},
            ).scalar()
            if not exists:
                connection.execute(text(f'CREATE DATABASE "{_TEST_ROOT_DB_NAME}"'))

        DatabaseManager.dispose_engine(_TEST_ROOT_DB_NAME)
        migration_manager = RootMigrationManager()
        if not migration_manager.upgrade():
            raise RuntimeError(f"Failed to run root migrations for {_TEST_ROOT_DB_NAME}")

        yield _TEST_ROOT_DB_NAME
    finally:
        DatabaseManager.dispose_engine(_TEST_ROOT_DB_NAME)
        with admin_engine.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": _TEST_ROOT_DB_NAME},
            )
            connection.execute(text(f'DROP DATABASE IF EXISTS "{_TEST_ROOT_DB_NAME}"'))
        admin_engine.dispose()


@pytest.fixture(scope="session")
def redis_client(root_test_database):
    client = Redis.from_url(os.environ["REDIS_URL"], decode_responses=False)
    client.ping()
    yield client
    client.close()


@pytest.fixture(autouse=True)
def cleanup_redis_state(redis_client):
    yield

    for pattern in (
        "tauto:cache:*",
        "tauto:jwt_blacklist:*",
        "tauto:ratelimit:*",
        "tauto:otp:*",
        "tauto:otp_cooldown:*",
    ):
        keys = list(redis_client.scan_iter(match=pattern))
        if keys:
            redis_client.delete(*keys)


@pytest.fixture
def root_db(root_test_database):
    from shared.database import DatabaseManager

    SessionLocal = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=DatabaseManager.get_engine(root_test_database),
    )
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def root_client(root_test_database, redis_client):
    with (
        patch("shared.observability.telemetry.init_telemetry"),
        patch("shared.observability.telemetry.instrument_app"),
        patch("shared.observability.telemetry.is_metrics_enabled", return_value=False),
    ):
        from root.app import create_app

        app = create_app()
        with TestClient(app) as client:
            yield client


@pytest.fixture
def csrf_headers(root_client):
    """Header dict with a fresh CSRF token, mirroring what fetchAPI attaches
    to every mutating request in production (front/src/lib/api/fetcher.ts)."""
    token = root_client.get("/api/csrf-token").json()["csrf_token"]
    return {"X-CSRFToken": token}
