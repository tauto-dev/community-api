"""Database settings: where the databases are and how the pools are sized.

Read once from the environment at import (after loading the service's dev.env
for local development). ``root_db_name()`` re-reads its variable on each call.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from shared.observability.logging import get_logger

logger = get_logger(__name__)


def _running_in_docker() -> bool:
    return Path("/.dockerenv").exists() or os.getenv("DOCKER_CONTAINER") == "1"


def _detect_service() -> str:
    """Detect which API service is running (root/tenant/billing)."""
    explicit = (os.getenv("TAUTO_SERVICE") or "").strip().lower()
    if explicit in {"root", "tenant", "billing"}:
        return explicit

    argv = " ".join(sys.argv).lower()
    if "root." in argv or " root" in argv or "/root/" in argv:
        return "root"
    if "tenant." in argv or " tenant" in argv or "/tenant/" in argv:
        return "tenant"
    if "billing." in argv or " billing" in argv or "/billing/" in argv:
        return "billing"
    return ""


def _load_env() -> None:
    """Load environment variables for local development.

    Only service-specific files are supported:
    - root/dev.env
    - tenant/dev.env

    These files are for local development convenience. In production, environment
    variables should be injected by the runtime platform.
    """
    here = Path(__file__).resolve()
    api_dir = here.parents[1]
    cwd = Path.cwd()
    service = _detect_service()

    service_candidates = []
    if service:
        service_candidates = [
            api_dir / service / "dev.env",
            cwd / service / "dev.env",
        ]

    candidates = [*service_candidates]
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.exists():
            load_dotenv(candidate, override=False)


_load_env()

DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")
DB_HOST = os.getenv("DB_HOST")
if not DB_HOST:
    # If the API runs inside Docker and PostgreSQL runs as a compose service,
    # 127.0.0.1 points to the API container itself. Use the service name.
    DB_HOST = "database" if _running_in_docker() else "127.0.0.1"
DB_PORT = os.getenv("DB_PORT", "5432")
ROOT_DB_NAME = os.getenv("ROOT_DB_NAME", "tauto")
ADMIN_DB_NAME = os.getenv("ADMIN_DB_NAME", "postgres")

# Platform databases beyond root/admin (e.g. the cloud billing database), added
# by the cloud package at load time (``shared.cloud_loader.load_cloud``) so core
# never names them. Protected from eviction, never a tenant, reserved as a name.
_extra_platform_dbs: set[str] = set()


def register_platform_database(name: str) -> None:
    _extra_platform_dbs.add(name)


def extra_platform_databases() -> frozenset[str]:
    return frozenset(_extra_platform_dbs)


def root_db_name() -> str:
    """The root database name, resolved now rather than at import.

    ``ROOT_DB_NAME`` above is frozen the moment this module is first imported.
    That is fine for a running service — the environment does not change under
    it — but wrong for anything that redirects the variable afterwards. The
    integration suite does exactly that: it points ``ROOT_DB_NAME`` at a
    throwaway database, and because ``shared.database`` was already imported the
    assignment did nothing, so the suite migrated and mutated the developer's
    real root database instead.

    Anything choosing *which* database to operate on should call this. The
    constant stays for the many call sites that simply name the root database
    inside a running process.
    """
    return os.getenv("ROOT_DB_NAME", "tauto")


# Per-engine pool sizing. Every replica opens up to
# (DB_POOL_SIZE + DB_MAX_OVERFLOW) connections *per database* it touches, so
# these must stay small enough that replicas × databases fits PostgreSQL's
# max_connections. pool_use_lifo keeps the working set of connections hot and
# lets idle overflow connections age out instead of being round-robined.
DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "5"))
DB_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "5"))
DB_POOL_TIMEOUT = int(os.getenv("DB_POOL_TIMEOUT", "30"))

# Forward-compat for a transaction-mode connection pooler (PgBouncer et al.):
# psycopg3 auto-prepares statements after a few executions, and those prepared
# statements are bound to a backend the pooler may hand to someone else.
# Default FALSE — no behaviour change until a pooler is actually deployed.
DB_DISABLE_SERVER_PREPARE = os.getenv("DB_DISABLE_SERVER_PREPARE", "false").lower() in (
    "true",
    "1",
    "yes",
)
