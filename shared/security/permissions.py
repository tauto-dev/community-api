"""
Shared permission domain helpers.

Defines canonical resource groups and RBAC permission helpers used across
Root API and Tenant API so role endpoint payloads can target both domains
without ambiguity.
"""

from __future__ import annotations

from collections.abc import Iterable

# ── Resource type registries ─────────────────────────────────────

TENANT_RESOURCE_TYPES: list[str] = [
    "projects",
    "credentials",
    "hosts",
    "inventories",
    "plays",
    "runs",
    "roles",
    "namespace_users",
    "statistics",
    "sso",
    "cluster",
    "topology",
    "security",
    "connected-networks",
    "notifications",
    "billing",
    "workflows",
    "approvals",
]

ROOT_RESOURCE_TYPES: list[str] = [
    "namespace",
]

INTERNAL_RESOURCE_TYPES: list[str] = [
    "blueprints",
]

ROLE_RESOURCE_TYPES: list[str] = [*TENANT_RESOURCE_TYPES, *ROOT_RESOURCE_TYPES]
TOKEN_RESOURCE_TYPES: list[str] = [
    *TENANT_RESOURCE_TYPES,
    *ROOT_RESOURCE_TYPES,
    *INTERNAL_RESOURCE_TYPES,
]

PERMISSION_FLAGS_ORDER: str = "rwd"

ACTION_TO_FLAG: dict[str, str] = {
    "read": "r",
    "write": "w",
    "delete": "d",
}


# ── Normalization helpers ─────────────────────────────────────────


def _normalize_flags(flags: str) -> str:
    unique = set(flags)
    invalid = sorted(ch for ch in unique if ch not in set(PERMISSION_FLAGS_ORDER))
    if invalid:
        raise ValueError(f"Invalid permission flag(s): {', '.join(invalid)}")
    return "".join(ch for ch in PERMISSION_FLAGS_ORDER if ch in unique)


def normalize_permission_value(value: str | list[str]) -> str:
    """Normalize a permission value to compact flag format (e.g. ``rwd``).

    Accepts either a flag string (``"rw"``) or an action array
    (``["read", "write"]``).
    """
    if isinstance(value, str):
        return _normalize_flags(value)

    if isinstance(value, list):
        flags: list[str] = []
        for action in value:
            if action not in ACTION_TO_FLAG:
                raise ValueError(
                    f"Invalid action '{action}'. Valid actions: "
                    + ", ".join(sorted(ACTION_TO_FLAG))
                )
            flags.append(ACTION_TO_FLAG[action])
        return _normalize_flags("".join(flags))

    raise ValueError("Permission value must be a flag string or an array of actions")


def normalize_role_endpoints(endpoints: dict) -> dict[str, str]:
    """Validate and normalize role endpoints for tenant + root resources."""
    if not isinstance(endpoints, dict):
        raise ValueError("Role endpoints payload must be an object")

    normalized: dict[str, str] = {}
    for resource, value in endpoints.items():
        if resource not in ROLE_RESOURCE_TYPES:
            raise ValueError(
                f"Invalid resource '{resource}'. Allowed resources: "
                + ", ".join(ROLE_RESOURCE_TYPES)
            )
        normalized_value = normalize_permission_value(value)
        if normalized_value:
            normalized[resource] = normalized_value
    return normalized


# ── Permission checking ───────────────────────────────────────────


def has_required_permission(
    value: str | list[str] | None,
    required_flag: str,
) -> bool:
    """Return True when *value* contains *required_flag*.

    Args:
        value: A permission flag string, action array, or None.
        required_flag: A single flag character (``"r"``, ``"w"``, or ``"d"``).

    Returns:
        True if the normalized value includes the required flag, False otherwise.
    """
    if required_flag not in set(PERMISSION_FLAGS_ORDER):
        raise ValueError(f"Invalid required permission flag '{required_flag}'")

    if value is None:
        return False

    try:
        normalized = normalize_permission_value(value)
    except ValueError:
        return False

    return required_flag in normalized


def filter_visible(
    resources: Iterable[str],
    hidden: Iterable[str],
) -> list[str]:
    """Return *resources* with all entries from *hidden* removed."""
    hidden_set = set(hidden)
    return [r for r in resources if r not in hidden_set]


__all__ = [
    "TENANT_RESOURCE_TYPES",
    "ROOT_RESOURCE_TYPES",
    "INTERNAL_RESOURCE_TYPES",
    "ROLE_RESOURCE_TYPES",
    "TOKEN_RESOURCE_TYPES",
    "PERMISSION_FLAGS_ORDER",
    "ACTION_TO_FLAG",
    "normalize_permission_value",
    "normalize_role_endpoints",
    "has_required_permission",
    "filter_visible",
]
