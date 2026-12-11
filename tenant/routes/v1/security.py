"""
Namespace security settings routes  (Tier 2 — tenant API).

These endpoints manage namespace-level security policy.  Individual user
TOTP/2FA settings live on the account API (``/api/v1/users/me/2fa/*``) and
are self-service — they are never gated by this permission.

Permission matrix mapping
─────────────────────────
  security:r  →  GET  /api/v1/security   (read current policy)
  security:w  →  PATCH /api/v1/security  (update policy — require_2fa toggle)

Any namespace member can read security settings (NamespaceMemberAuth).
Writing requires an explicit ``security:w`` permission — granted by default
to the admin role.  Roles with ``namespace:d`` are automatically backfilled
with ``security:rwd`` by the ``f3a9b1c7e4d8`` migration.

Namespace data (require_2fa) is stored in the **root** database Namespace
table.  This route reads the tenant DB only for auth, then cross-queries the
root DB for the actual setting value — the same pattern used by ``sso.py``.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from shared.models.Namespace import Namespace
from shared.security.auth import get_root_db_session
from tenant.utils.auth_context import NamespaceAuth, NamespaceMemberAuth

router = APIRouter(prefix="/api/v1/security", tags=["security"])


# ── Response / request schemas ────────────────────────────────────────────


class SecuritySettingsResponse(BaseModel):
    """Namespace-level security policy."""

    require_2fa: bool


class SecuritySettingsPatch(BaseModel):
    """Partial update for namespace security policy."""

    require_2fa: bool | None = None


# ── Routes ────────────────────────────────────────────────────────────────


@router.get("", response_model=SecuritySettingsResponse)
def get_security_settings(ctx: NamespaceMemberAuth):
    """
    Return the security policy for the current namespace.

    Any authenticated namespace member can read these settings — the value
    is needed to display the 2FA enforcement state to all users (e.g. during
    login or on the workspace overview).

    Does **not** require ``security:r``; membership in the namespace is enough.
    """
    for root_db in get_root_db_session():
        namespace = root_db.query(Namespace).filter_by(name=ctx.namespace).first()
        if not namespace:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Namespace not found",
            )
        return SecuritySettingsResponse(require_2fa=namespace.require_2fa)


@router.patch("", response_model=SecuritySettingsResponse)
def update_security_settings(payload: SecuritySettingsPatch, ctx: NamespaceAuth):
    """
    Update the security policy for the current namespace.

    Requires ``security:w`` permission.  By default only the admin role has
    this permission, but it can be delegated to custom roles via the IAM
    matrix without granting full namespace admin rights (``namespace:d``).

    Currently configurable:
    - ``require_2fa`` — when ``true``, every member must have TOTP enabled
      before they are allowed access; users are prompted to enrol on first
      login after this flag is set.
    """
    if payload.require_2fa is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No fields provided to update",
        )

    for root_db in get_root_db_session():
        namespace = root_db.query(Namespace).filter_by(name=ctx.namespace).first()
        if not namespace:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Namespace not found",
            )

        namespace.require_2fa = payload.require_2fa
        root_db.commit()

        return SecuritySettingsResponse(require_2fa=namespace.require_2fa)
