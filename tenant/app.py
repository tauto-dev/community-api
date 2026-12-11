"""
Tenant API Application Factory

Creates a tenant-scoped FastAPI application.
Handles all namespace-scoped resources (projects, credentials, inventories, etc.)
Each request targets a specific namespace via URL parameter.
"""

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

os.environ.setdefault("TAUTO_SERVICE", "tenant")


def _load_tenant_dev_env() -> None:
    """Load development env for Tenant API.

    Dev-only convenience: production env variables should be injected by the
    runtime environment (containers/orchestrator/secrets manager).
    """
    env_file = Path(__file__).with_name("dev.env")
    if env_file.exists():
        load_dotenv(env_file, override=False)


_load_tenant_dev_env()

from shared.env import assert_edition_config, is_community
from shared.observability.logging import configure_logging, get_logger
from shared.web.errors import install_error_handlers
from shared.web.http import frontend_url

# Bootstrap structured logging before any logger is created.
configure_logging("tauto-tenant")

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from shared.cloud_loader import load_cloud
from shared.database import DatabaseManager
from shared.database.engine_sweeper import start_engine_sweeper, stop_engine_sweeper
from shared.database.migrations import auto_migrate_tenants
from shared.middleware.logging_middleware import RequestLoggingMiddleware
from shared.observability.sentry import init_error_tracking
from shared.observability.telemetry import init_telemetry, instrument_app, is_metrics_enabled
from shared.routes.health import build_health_router
from shared.routes.metrics import router as metrics_router
from shared.security.auth import configure_auth
from shared.security.cors import get_cors_config
from shared.security.csrf import CSRFMiddleware
from shared.security.sessions import get_session_middleware_config
from shared.settings import CoreSettings
from tenant.mcp_server.server import mount_mcp
from tenant.routes.internal import router as tenant_internal_router
from tenant.routes.v1.routers import V1_ROUTERS
from tenant.services.ansible_images import verify_ansible_images
from tenant.services.audit_retention import start_audit_retention, stop_audit_retention
from tenant.services.monitor_admission import shutdown as shutdown_run_monitor_executor
from tenant.services.run_log_events import (
    run_log_event_broker,
)
from tenant.services.run_notifications import shutdown as shutdown_notifications
from tenant.services.run_reconciler import (
    start_periodic_reconciler,
    stop_periodic_reconciler,
)
from tenant.services.schedule_sweep import start_schedule_sweep, stop_schedule_sweep
from tenant.services.topology_events import (
    install_topology_session_events,
    remove_topology_session_events,
    topology_event_broker,
)
from tenant.services.workflow_engine import shutdown as shutdown_workflow_engine
from tenant.services.workflow_engine import workflow_run_event_broker

cloud = load_cloud("tenant.cloud")

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan handler for startup and shutdown events."""
    # Startup
    logger.info("Starting Tenant API application...")
    assert_edition_config()

    # OTLP push (traces+metrics+logs) — no-op unless OTEL_EXPORTER_OTLP_ENDPOINT is set.
    # Also wires the Prometheus reader behind /metrics when METRICS_ENABLED is set (see below).
    init_telemetry("tauto-tenant")

    # Error tracking (GlitchTip) — no-op unless SENTRY_DSN is set
    init_error_tracking("tauto-tenant")

    # Validate database connection before proceeding
    logger.info("Validating database connection...")
    # Blocking calls, and this lifespan runs on the event loop: in threads.
    server = await asyncio.to_thread(DatabaseManager.require_connection)
    logger.info("app.database_server", server=server)

    # Run auto-migration if enabled (advisory-locked, upgrade-only toward MIGRATION_TARGET)
    await asyncio.to_thread(auto_migrate_tenants)

    # Configure authentication
    settings = CoreSettings()
    configure_auth(settings.secret_key, settings.internal_shared_secret)

    # Store config in app state for access in routes
    app.state.secret_key = settings.secret_key
    app.state.fernet_secret_key = settings.fernet_secret_key
    app.state.internal_shared_secret = settings.internal_shared_secret
    app.state.frontend_url = frontend_url()

    # Fail fast when a configured Ansible runner image is missing from its registry.
    # In a thread: it makes blocking registry calls with 10 s timeouts, and this
    # lifespan runs on the event loop.
    await asyncio.to_thread(verify_ansible_images)

    logger.info("Tenant API application initialized")

    # Each stop is registered right after its start, so shutdown runs them in
    # reverse order, and every one runs even when an earlier one raises.
    async with AsyncExitStack() as stack:
        # Started lazily on first use; stopped last.
        stack.callback(shutdown_notifications, wait=False)
        stack.callback(shutdown_workflow_engine, wait=False)
        stack.callback(shutdown_run_monitor_executor, wait=False)

        install_topology_session_events()
        stack.callback(remove_topology_session_events)
        topology_event_broker.start()
        stack.push_async_callback(topology_event_broker.stop)
        run_log_event_broker.start()
        stack.push_async_callback(run_log_event_broker.stop)
        workflow_run_event_broker.start()
        stack.push_async_callback(workflow_run_event_broker.stop)

        # Start the guard that fails runs exceeding JOB_MAX_EXECUTION_TIME. Its
        # first tick is immediate, which is what used to be a separate unlocked
        # `reconcile_stale_runs()` call here: that ran on *every* replica's boot,
        # sweeping every tenant DB and the Kubernetes API N times over, and raised
        # `RuntimeError` on failure — so one unreachable cluster crash-looped the
        # whole fleet at startup. The reconciler covers the same ground under its
        # advisory lock and merely skips a tick when it can't.
        start_periodic_reconciler()
        stack.callback(stop_periodic_reconciler)
        if cloud and not is_community():
            cloud.background(stack)
        start_schedule_sweep()
        stack.callback(stop_schedule_sweep)
        start_audit_retention()
        stack.callback(stop_audit_retention)

        # Bound this process's per-tenant engine cache (see engine_sweeper docstring)
        start_engine_sweeper()
        stack.callback(stop_engine_sweeper, wait=True)
        stack.callback(logger.info, "Shutting down Tenant API application...")

        # The MCP endpoint's session manager (stateless: one transport per request)
        async with app.state.mcp_session_manager.run():
            yield


def create_app(config: dict | None = None) -> FastAPI:
    """
    Factory function for tenant API.
    Runs as a standalone FastAPI application on its own port.
    """
    from tenant.services.audit import install as install_audit_log

    install_audit_log()
    app = FastAPI(
        title="Tauto Tenant API",
        description="Tenant-scoped API for managing projects, credentials, inventories, and more",
        version="1.0.0",
        lifespan=lifespan,
    )

    # CORS middleware
    app.add_middleware(CORSMiddleware, **get_cors_config())

    # Session middleware (for maintaining session state)
    # Its own cookie (and its own SECRET_KEY): the tenant API never reads the
    # root API's session. The SSO gate learns who is signed in from a
    # root-minted gate ticket instead (shared.cloud.gate_ticket.create_gate_ticket).
    session_config = get_session_middleware_config(cookie_name="tauto_tenant_session")
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_config["secret_key"],
        session_cookie=session_config["session_cookie"],
        max_age=session_config["max_age"],
        same_site=session_config["same_site"],
        https_only=session_config["https_only"],
    )

    # CSRF protection for mutating requests (internal service-to-service calls
    # use X-Internal-Secret, not a browser session, so they're exempt)
    app.add_middleware(
        CSRFMiddleware,
        # /scim/v2 is bearer-token-only (IdP calls, no browser session cookie) —
        # CSRF tokens protect session-cookie state, which doesn't exist here.
        # Same for /mcp: MCP clients authenticate with a bearer token only.
        # /hooks/v1 is signed by GitHub/GitLab or keyed per play (no cookie either).
        exempt_paths=["/internal/v1/tenant", "/scim/v2", "/mcp", "/hooks/v1"],
    )

    # Request lifecycle logging (generates X-Request-ID, logs request/response)
    app.add_middleware(RequestLoggingMiddleware)

    # Register routers
    app.include_router(build_health_router())
    app.include_router(tenant_internal_router)
    # Expose GET /metrics (Prometheus scrape / pull mode) — no-op unless METRICS_ENABLED is set
    if is_metrics_enabled():
        app.include_router(metrics_router)
    for router in V1_ROUTERS:
        app.include_router(router)
    mount_mcp(app)  # /mcp + OAuth protected-resource metadata
    if cloud and not is_community():
        cloud.register(app)

    # Shared envelope: HTTP errors, validation errors, 404 and 500.
    install_error_handlers(app)

    # Instrument here, not at module level: each wsgi.py serves its own
    # create_app() instance, which a module-level call never reached.
    instrument_app(app)

    return app


# Create default app instance
app = create_app()
