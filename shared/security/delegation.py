"""Delegation rule: nobody hands out access they don't hold.

Applies wherever a user gives access to someone or something else: editing a
role's permissions, assigning roles to a user, inviting with roles (API tokens
use the same rule in ``root/services/token_permissions.py``). Without it,
``roles:w`` or ``namespace_users:w`` would silently be full admin: edit your own
role, or assign yourself ``admin``.

Flags already present may stay (the check looks at what is *added*), so
editing something that holds more than you never fails as long as you don't
raise it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from fastapi import HTTPException, status

from shared.security.permissions import (
    ACTION_TO_FLAG,
    PERMISSION_FLAGS_ORDER,
    normalize_permission_value,
)

Flags = dict[str, str]


def _ordered(flags: set[str]) -> str:
    return "".join(flag for flag in PERMISSION_FLAGS_ORDER if flag in flags)


def role_flags(roles: Iterable) -> Flags:
    """Union of the roles' endpoints, as ``{resource: "rwd"}``."""
    merged: dict[str, set[str]] = {}
    for role in roles:
        for resource, value in (role.endpoints or {}).items():
            merged.setdefault(resource, set()).update(normalize_permission_value(value))
    return {resource: _ordered(f) for resource, f in merged.items() if f}


def grantable_flags(roles: Iterable, api_token=None) -> Flags:
    """What the caller may hand out: their roles' flags, capped by their API token.

    Effective access with a token is token ∩ roles (tenant/utils/auth_api_token.py),
    so a narrow token can't be used to grant what it can't do itself.
    """
    flags = role_flags(roles)
    if api_token is None:
        return flags
    token = {
        resource: {ACTION_TO_FLAG[a] for a in actions if a in ACTION_TO_FLAG}
        for resource, actions in (api_token.permissions or {}).items()
    }
    capped = {r: set(f) & token.get(r, set()) for r, f in flags.items()}
    return {resource: _ordered(f) for resource, f in capped.items() if f}


def denied(requested: Mapping[str, str], grantable: Mapping[str, str], already=None) -> list[str]:
    """``resource:flag`` pairs in *requested* that are neither held nor already there."""
    already = already or {}
    return [
        f"{resource}:{flag}"
        for resource, flags in requested.items()
        for flag in normalize_permission_value(flags)
        if flag not in already.get(resource, "") and flag not in grantable.get(resource, "")
    ]


def ensure_can_grant(
    requested: Mapping[str, str], grantable: Mapping[str, str], already=None
) -> None:
    """403 when a role edit adds a flag the caller doesn't hold."""
    missing = denied(requested, grantable, already)
    if missing:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You can't grant {', '.join(missing)}: your own roles don't have it.",
        )


def ensure_can_assign(roles: Iterable, grantable: Mapping[str, str]) -> None:
    """403 when a role being assigned grants a flag the caller doesn't hold."""
    for role in roles:
        missing = denied(role_flags([role]), grantable)
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"You can't assign the '{role.name}' role: it grants "
                    f"{', '.join(missing)}, which your own roles don't have."
                ),
            )
