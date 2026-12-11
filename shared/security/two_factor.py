"""
Shared 2FA requirement check.

After any successful credential validation (password, OTP, OAuth) call
``check_2fa_requirement`` to decide whether to return a full JWT or a
short-lived partial token that requires TOTP completion.
"""

from __future__ import annotations

from shared.models.UserTOTP import UserTOTP
from shared.security.activity import ensure_enabled, mark_active
from shared.security.jwt import create_jwt_token, create_partial_jwt_token


def check_2fa_requirement(user, db, secret_key: str) -> dict:
    """Return the appropriate login response dict.

    Checks whether any namespace the user belongs to requires 2FA and
    whether the user has 2FA configured.

    Returns one of:
    - Full JWT response: ``{ "data": token, "username": ..., "exp": ... }``
    - Partial token + ``requires_2fa``: TOTP challenge needed
    - Partial token + ``requires_2fa_setup``: user must configure 2FA first
    """
    ensure_enabled(user)
    # 2FA applies when the user turned it on, or when one of their namespaces enforces it
    db_totp = db.query(UserTOTP).filter_by(user_id=user.id, enabled=True).first()
    requires_2fa = db_totp is not None or any(
        getattr(ns, "require_2fa", False) for ns in (user.namespaces or [])
    )

    if not requires_2fa:
        token, exp_ms = create_jwt_token(
            user.id, secret_key, token_version=getattr(user, "token_version", 0)
        )
        mark_active(db, user.id)
        return {"data": token, "username": user.name, "exp": exp_ms}

    partial_token, partial_exp = create_partial_jwt_token(user.id, secret_key)

    if db_totp:
        return {
            "requires_2fa": True,
            "partial_token": partial_token,
            "username": user.name,
        }
    else:
        return {
            "requires_2fa_setup": True,
            "partial_token": partial_token,
            "username": user.name,
        }
