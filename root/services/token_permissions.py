"""Namespace-scoped permission ceilings for API tokens."""

from __future__ import annotations

from collections.abc import Sequence

from shared.database import DatabaseManager, session_scope
from shared.models.Namespace import Namespace
from shared.models.Role import Role
from shared.models.User import User
from shared.security.namespace_rbac import find_member
from shared.security.permissions import (
    ACTION_TO_FLAG,
    PERMISSION_FLAGS_ORDER,
    normalize_permission_value,
)
from shared.security.sso_verification import is_sso_enforced, is_sso_verified

FLAG_TO_ACTION = {flag: action for action, flag in ACTION_TO_FLAG.items()}


def collect_role_permissions(roles: Sequence[Role]) -> dict[str, list[str]]:
    """Union all role grants into a deterministic resource-to-actions map."""
    flags_by_resource: dict[str, set[str]] = {}
    for role in roles:
        for resource, value in (role.endpoints or {}).items():
            normalized = normalize_permission_value(value)
            if normalized:
                flags_by_resource.setdefault(resource, set()).update(normalized)

    return {
        resource: [FLAG_TO_ACTION[flag] for flag in PERMISSION_FLAGS_ORDER if flag in flags]
        for resource, flags in sorted(flags_by_resource.items())
    }


def get_namespace_token_permissions(
    user: User,
    namespace: Namespace,
) -> dict[str, list[str]]:
    """Return token capabilities granted to *user* in exactly one namespace.

    Nothing while the namespace enforces SSO and *user* has not passed it: an
    API token skips the SSO gate on every later request, so it may only be
    minted from a session that went through it.
    """
    if not namespace.name or not DatabaseManager.database_exists(namespace.name):
        return {}

    with session_scope(namespace.name) as session:
        if is_sso_enforced(session) and not is_sso_verified(user.id, namespace.name):
            return {}
        namespace_user = find_member(session, user.id)
        if not namespace_user or not namespace_user.roles:
            return {}
        return collect_role_permissions(namespace_user.roles)


def validate_requested_permissions(
    requested: dict[str, list[str] | str],
    allowed: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Validate and normalize a requested token scope against its permission ceiling."""
    if not isinstance(requested, dict):
        raise ValueError("Permissions must be a JSON object.")

    validated: dict[str, list[str]] = {}
    for resource, value in requested.items():
        normalized = normalize_permission_value(value)
        actions = [FLAG_TO_ACTION[flag] for flag in PERMISSION_FLAGS_ORDER if flag in normalized]
        if not actions:
            continue

        allowed_actions = set(allowed.get(resource, []))
        denied = [action for action in actions if action not in allowed_actions]
        if denied:
            denied_pairs = ", ".join(f"{resource}:{action}" for action in denied)
            raise PermissionError(f"Token permission escalation is not allowed: {denied_pairs}")
        validated[resource] = actions

    return validated
