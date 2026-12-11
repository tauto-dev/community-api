"""Namespace names. A name is also a Postgres database and a Kubernetes
namespace, so root (namespace creation) and tenant (database provisioning)
check it with the same rules."""

import re

from shared.database.config import ADMIN_DB_NAME, ROOT_DB_NAME, extra_platform_databases

NAME_RE = re.compile(r"[a-z][a-z0-9]{1,31}")

# Platform databases and Kubernetes namespaces a tenant must never be named
# after. Anything else already present is caught by the database_exists check.
_BASE_RESERVED = frozenset(
    {
        ROOT_DB_NAME,
        ADMIN_DB_NAME,
        "postgres",
        "template0",
        "template1",
        "tauto",
        "keycloak",
        "metabase",
        "default",
        "argocd",
        "kyverno",
        "monitoring",
        "admin",
        "root",
    }
)


def reserved_namespaces() -> frozenset[str]:
    """Reserved names, including platform databases the cloud package registered."""
    return _BASE_RESERVED | extra_platform_databases()


def is_valid_namespace_name(name: str) -> bool:
    return bool(NAME_RE.fullmatch(name)) and name not in reserved_namespaces()
