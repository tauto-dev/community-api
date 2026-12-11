"""
Root API Application Factory

Creates the control-plane FastAPI application handling:
- Authentication (login, register, logout, SSO)
- User lifecycle management
- Namespace/tenant provisioning
- Invitation management
- SSO auth flows (delegated to Tenant API)
"""

import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

os.environ.setdefault("TAUTO_SERVICE", "root")


def _load_root_dev_env() -> None:
    """Load development env for Root API.

    Dev-only convenience: production env variables should be injected by the
    runtime environment (containers/orchestrator/secrets manager).
    """
    env_file = Path(__file__).with_name("dev.env")
    if env_file.exists():
        load_dotenv(env_file, override=False)


_load_root_dev_env()

from shared.observability.logging import configure_logging, get_logger
from shared.web.errors import install_error_handlers

# Bootstrap structured logging before any logger is created.
configure_logging("tauto-root")

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from root.routes.v1.account import router as account_router
from root.routes.v1.account_email import router as account_email_router
from root.routes.v1.auth import router as auth_router
from root.routes.v1.auth_session import router as auth_session_router
from root.routes.v1.config import router as config_router
from root.routes.v1.internal_community import router as internal_community_router
from root.routes.v1.invitation_admin import router as invitation_admin_router
from root.routes.v1.invitation_preview import router as invitation_preview_router
from root.routes.v1.invitations import router as invitations_router
from root.routes.v1.mcp_oauth import MCP_OAUTH_PATHS, build_mcp_auth_routes
from root.routes.v1.mcp_oauth import router as mcp_oauth_router
from root.routes.v1.namespaces import instance_router
from root.routes.v1.namespaces import router as namespaces_router
from root.routes.v1.oauth import _register_providers as register_oauth_providers
from root.routes.v1.oauth import router as oauth_router
from root.routes.v1.password_reset import router as password_reset_router
from root.routes.v1.token_management import router as token_management_router
from root.routes.v1.tokens import router as tokens_router
from root.routes.v1.two_factor import router as two_factor_router
from root.routes.v1.two_factor_setup import router as two_factor_setup_router
from root.routes.v1.user_account_deletion import router as user_account_deletion_router
from root.routes.v1.users import router as users_router
from root.services import community
from root.services.admin_seed import seed_admin_namespace_roles, seed_admin_user
from root.services.peer_services import validate_peer_services
from shared.cloud_loader import load_cloud
from shared.database import ROOT_DB_NAME, DatabaseManager
from shared.database.engine_sweeper import start_engine_sweeper, stop_engine_sweeper
from shared.database.migrations import auto_migrate_root
from shared.env import assert_edition_config, is_community
from shared.middleware.logging_middleware import RequestLoggingMiddleware
from shared.observability.sentry import init_error_tracking
from shared.observability.telemetry import init_telemetry, instrument_app, is_metrics_enabled
from shared.routes.health import FeatureCheck, build_health_router
from shared.routes.metrics import router as metrics_router
from shared.security.auth import configure_auth
from shared.security.cors import get_cors_config
from shared.security.csrf import CSRFMiddleware
from shared.security.csrf import router as csrf_router
from shared.security.sessions import get_session_middleware_config
from shared.settings import CoreSettings
from shared.web.http import frontend_url

cloud = load_cloud("root.cloud")

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan handler for startup and shutdown events."""
    # Startup
    logger.info("Starting Root API application...")
    assert_edition_config()

    # OTLP push (traces+metrics+logs) — no-op unless OTEL_EXPORTER_OTLP_ENDPOINT is set.
    # Also wires the Prometheus reader behind /metrics when METRICS_ENABLED is set (see below).
    init_telemetry("tauto-root")

    # Error tracking (GlitchTip) — no-op unless SENTRY_DSN is set
    init_error_tracking("tauto-root")

    # Validate database connection before proceeding
    logger.info("Validating database connection...")
    logger.info("app.database_server", server=DatabaseManager.require_connection())

    # Run auto-migration if enabled (advisory-locked, upgrade-only toward MIGRATION_TARGET)
    auto_migrate_root()

    # Validate root database exists
    logger.info("app.root_database", server=DatabaseManager.require_connection(ROOT_DB_NAME))

    # Seed bootstrap admin user from env vars (idempotent)
    seed_admin_user()
    # Ensure admin user has the admin role in every namespace they belong to.
    seed_admin_namespace_roles()
    if is_community():
        db = DatabaseManager.create_session(ROOT_DB_NAME)
        try:
            community.ensure_namespace(db)
        finally:
            db.close()

    # Configure authentication
    settings = CoreSettings()
    configure_auth(settings.secret_key, settings.internal_shared_secret, tokens="sign")

    # Store config in app state for access in routes
    app.state.secret_key = settings.secret_key
    app.state.fernet_secret_key = settings.fernet_secret_key
    app.state.internal_shared_secret = settings.internal_shared_secret
    app.state.frontend_url = frontend_url()

    # Peer services must be addressable before anything acts on their answers.
    validate_peer_services()

    # Advance closures for namespaces that lost their last member. Safe on every
    # replica: the sweep takes a non-blocking advisory lock and losers skip.
    if cloud and not is_community():
        cloud.start_background()

    logger.info("Root API application initialized")

    start_engine_sweeper()
    try:
        yield
    finally:
        logger.info("Shutting down Root API application...")
        try:
            if cloud and not is_community():
                cloud.stop_background()
        finally:
            stop_engine_sweeper(wait=True)


def create_app(config: dict | None = None) -> FastAPI:
    """
    Factory function for root/control-plane API.
    """
    app = FastAPI(
        title="Tauto Root API",
        description="Control-plane API for authentication, users, and namespace management",
        version="1.0.0",
        lifespan=lifespan,
    )

    # CORS middleware
    app.add_middleware(CORSMiddleware, **get_cors_config())

    # Session middleware for SSO state
    session_config = get_session_middleware_config()
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_config["secret_key"],
        session_cookie=session_config["session_cookie"],
        max_age=session_config["max_age"],
        same_site=session_config["same_site"],
        https_only=session_config["https_only"],
    )

    # CSRF protection for mutating requests (login/register/identify/logout are
    # hit by the frontend's server actions with raw fetch(), before a CSRF
    # token has been fetched, so they're exempt; refresh is hit the same way
    # from the Edge middleware in proxy.ts, which can't reach the CSRF-token
    # cookie/cache flow either)
    app.add_middleware(
        CSRFMiddleware,
        exempt_paths=[
            "/api/v1/auth/login",
            "/api/v1/auth/register",  # also /register/verify and /register/resend
            "/api/v1/auth/identify",
            "/api/v1/auth/logout",
            "/api/v1/auth/refresh",
            # Email-code login (send + verify): pre-auth, called like login above.
            "/api/v1/auth/otp/",
            # Community reset-link redemption: the single-use token is the credential.
            "/api/v1/auth/password-reset",
            # Community invite preview: public, pre-auth, read-only (POST only to keep the token out of the URL).
            "/api/v1/invitations/preview",
            # Social sign-in, pre-auth and called server-side by the front: the
            # single-use state + the provider's code (shared.security.oauth_flow)
            # is the credential.
            "/api/v1/auth/oauth/",
            # Tenant -> root account removal (community): authenticated by X-Internal-Secret.
            "/internal/v1/community",
            # MCP OAuth endpoints authenticate with PKCE / client credentials, never cookies.
            *MCP_OAUTH_PATHS,
        ],
    )

    # Request lifecycle logging (generates X-Request-ID, logs request/response)
    app.add_middleware(RequestLoggingMiddleware)

    # Register routers
    app.include_router(
        build_health_router(
            db_name=ROOT_DB_NAME,
            features=[]
            if is_community()
            else [
                FeatureCheck("billing", "BILLING_ENABLED"),
                FeatureCheck(
                    "namespace_purge", "NAMESPACE_PURGE_ENABLED", depends_on=("database",)
                ),
            ],
        )
    )
    # Expose GET /metrics (Prometheus scrape / pull mode) — no-op unless METRICS_ENABLED is set
    if is_metrics_enabled():
        app.include_router(metrics_router)
    app.include_router(csrf_router)
    app.include_router(config_router)
    app.include_router(auth_router)
    app.include_router(auth_session_router)
    app.include_router(users_router)
    app.include_router(user_account_deletion_router)
    app.include_router(namespaces_router)
    app.include_router(invitations_router)
    app.include_router(invitation_admin_router)
    if is_community():
        app.include_router(invitation_preview_router)
        app.include_router(instance_router)
        app.include_router(password_reset_router)
        app.include_router(internal_community_router)
    app.include_router(tokens_router)
    app.include_router(token_management_router)
    register_oauth_providers()  # per app: the edition picks the providers
    app.include_router(oauth_router)
    app.include_router(account_router)
    app.include_router(account_email_router)
    app.include_router(two_factor_router)
    app.include_router(two_factor_setup_router)
    app.include_router(mcp_oauth_router)
    if cloud and not is_community():
        cloud.register(app)
    # MCP OAuth authorization server (metadata, /authorize, /token, /register, /revoke)
    app.router.routes.extend(build_mcp_auth_routes())

    # Shared envelope: HTTP errors, validation errors, 404 and 500.
    install_error_handlers(app)

    # Instrument here, not at module level: each wsgi.py serves its own
    # create_app() instance, which a module-level call never reached.
    instrument_app(app)

    return app


# Create default app instance
app = create_app()
