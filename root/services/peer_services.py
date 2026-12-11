"""Startup check: every enabled integration has its peer service URL configured."""

import os

from shared.observability.logging import get_logger
from shared.security.internal_client import service_url

logger = get_logger(__name__)


def _flag_enabled(name: str) -> bool:
    return os.getenv(name, "false").lower() in ("true", "1", "yes")


def validate_peer_services() -> None:
    """Refuse to start when a feature is switched on but its peer is unaddressable.

    A static assertion, deliberately not a health check: it reads env vars only,
    so it cannot flap and cannot fail because a peer happens to be restarting.

    The reason it aborts startup rather than warning is that the namespace reaper
    acts on what billing tells it. When ``BILLING_API_URL`` was unset the reaper
    read the silence as "this namespace's billing is closed" and scheduled the
    namespace for deletion with its Stripe subscription still live. The call
    sites now fail closed, but a deployment that silently never closes a single
    namespace is its own failure — better to not boot than to run a lifecycle
    that can never complete.

    The tenant API is always required: it creates every new namespace's
    database (root ships no tenant code).
    """
    missing = [
        f"{var} (required{f' because {flag} is enabled' if flag else ''} — root needs it to {purpose})"
        for var, flag, purpose in (
            ("BILLING_API_URL", "BILLING_ENABLED", "close and reopen billing accounts"),
            ("TENANT_API_URL", None, "create tenant databases and tear down namespaces"),
        )
        if (flag is None or _flag_enabled(flag)) and service_url(var) is None
    ]
    if missing:
        for entry in missing:
            logger.error("app.missing_peer_service_configuration", entry=entry)
        raise RuntimeError("Cannot start API: " + "; ".join(missing))
