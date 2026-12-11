"""Unit test conftest — provides TestClient fixtures with mocked dependencies."""

from unittest.mock import patch

import pytest
from httpx import ASGITransport
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from sqlalchemy.orm import Session

from shared.models.Namespace import Namespace
from shared.models.User import User
from shared.observability import metrics as metrics_registry
from shared.observability import telemetry, telemetry_setup


@pytest.fixture(autouse=True)
def _no_real_postgres(monkeypatch):
    """Unit tests run on SQLite; a psycopg connection means a missed patch.

    pytest.fail is a BaseException, so code that swallows ``Exception`` (the
    billing display paths do) cannot hide the attempt.
    """
    import psycopg

    def refuse(*_a, **_k):
        pytest.fail("unit test tried to open a real PostgreSQL connection")

    monkeypatch.setattr(psycopg, "connect", refuse)
    monkeypatch.setattr(psycopg.Connection, "connect", refuse)


@pytest.fixture(autouse=True)
def _no_real_redis(monkeypatch, mock_redis):
    """Unit tests never depend on a Redis server being up.

    Without a default, tests pass on a laptop that runs Redis and fail on a clean
    CI runner (a 503 from the fail-closed JWT revocation check, a refused run-monitor
    lease, a login rate limiter that cannot load its script). Three seams:

    * ``shared.cache.client.get_redis`` and every module that did
      ``from shared.cache.client import get_redis`` (rebinding the source alone
      would miss those);
    * ``redis.Redis(connection_pool=...)``, which the JWT revocation check builds
      itself.

    A test that patches one of these itself (the fail-closed and admission tests
    do) runs after this and wins.
    """
    import sys

    from shared.cache import client

    real = client.get_redis
    monkeypatch.setattr(client, "get_redis", lambda: mock_redis)
    for name, module in list(sys.modules.items()):
        if name.startswith(("root", "tenant", "shared", "billing")) and (
            getattr(module, "get_redis", None) is real
        ):
            monkeypatch.setattr(module, "get_redis", lambda: mock_redis)
    monkeypatch.setattr("redis.Redis", lambda *_a, **_k: mock_redis)


@pytest.fixture
def sample_user(root_db: Session):
    """Create a sample user in the in-memory root DB."""
    user = User(
        name="testuser",
        email="test@example.com",
        # A legacy passlib pbkdf2_sha256 hash, as older accounts still have.
        password="$pbkdf2-sha256$29000$O2cMgbCWUiol5NybMwYA4A$wfcXoLivp.reEvv1F3VovLIPq5dRecnlVppAsWLRDLQ",
        email_verified=True,
        token_version=0,
    )
    root_db.add(user)
    root_db.commit()
    root_db.refresh(user)
    return user


@pytest.fixture
def sample_namespace(root_db: Session, sample_user):
    """Create a sample namespace in the in-memory root DB."""
    ns = Namespace(name="testnamespace", createdBy=sample_user.name)
    root_db.add(ns)
    sample_user.namespaces.append(ns)
    root_db.commit()
    root_db.refresh(ns)
    root_db.refresh(sample_user)
    return ns


@pytest.fixture
def root_client(root_db, sample_user, mock_redis, secret_key):
    """
    TestClient for the Root API with mocked DB and Redis.
    Patches dependency injection so routes use our in-memory DB.
    """
    from httpx import Client

    from shared.security.auth import configure_auth, get_root_db_session

    configure_auth(secret_key, "test-internal-secret")

    def _override_db():
        yield root_db

    with (
        patch(
            "shared.database.engine.DatabaseManager.validate_connection",
            return_value=(True, "test"),
        ),
        patch("shared.database.engine.DatabaseManager.get_session", return_value=root_db),
        patch("shared.observability.telemetry.init_telemetry"),
        patch("shared.observability.telemetry.instrument_app"),
        patch("shared.observability.telemetry.is_metrics_enabled", return_value=False),
        patch("shared.cache.client.get_redis", return_value=mock_redis),
    ):
        from root.app import create_app

        app = create_app()

        # Override the DB dependency
        from root.dependencies import get_root_db
        from shared.security.auth import get_root_db_session

        app.dependency_overrides[get_root_db] = _override_db
        app.dependency_overrides[get_root_db_session] = _override_db

        transport = ASGITransport(app=app)
        with Client(transport=transport, base_url="http://test") as client:
            yield client

        app.dependency_overrides.clear()


@pytest.fixture
def community(monkeypatch):
    """Run the test as a community-edition deployment."""
    monkeypatch.setenv("TAUTO_EDITION", "community")
    monkeypatch.setenv("FRONTEND_URL", "https://tauto.test")


# Metric-reading fixtures shared by the core and cloud cardinality tests.
def _clear_registry_caches() -> None:
    """Instruments are now cached in shared.observability.metrics, not per-module
    (see that module's docstring) — clearing there is what used to be
    ``module._instruments.cache_clear()`` per sweep module."""
    metrics_registry.counter.cache_clear()
    metrics_registry.gauge.cache_clear()
    metrics_registry.fleet_window_max.cache_clear()


@pytest.fixture
def metrics(monkeypatch):
    readers = [InMemoryMetricReader(), InMemoryMetricReader()]
    monkeypatch.setattr(
        "opentelemetry.exporter.prometheus.PrometheusMetricReader", lambda: readers[0]
    )
    monkeypatch.setattr(
        "opentelemetry.sdk.metrics.export.PeriodicExportingMetricReader",
        lambda *args, **kwargs: readers[1],
    )
    monkeypatch.setattr(telemetry_setup, "_build_metric_exporter", lambda *args: None)
    monkeypatch.setattr("opentelemetry.metrics.set_meter_provider", lambda provider: None)
    provider = telemetry_setup._setup_metrics("test", True, True, "http/protobuf")
    monkeypatch.setattr(telemetry, "get_meter", lambda: provider.get_meter("tauto"))
    _clear_registry_caches()
    yield provider, readers
    _clear_registry_caches()
    provider.shutdown()


@pytest.fixture
def points():
    def read(reader, name):
        data = reader.get_metrics_data()
        return [
            point
            for resource in data.resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
            if metric.name == name
            for point in metric.data.data_points
        ]

    return read
