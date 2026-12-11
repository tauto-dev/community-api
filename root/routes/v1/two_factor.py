"""Two-factor authentication at login and its status."""

from __future__ import annotations

import time

import jwt as _jwt
from fastapi import APIRouter, Form, Header, HTTPException, Request, status

from root.dependencies import RootDB
from root.schemas.two_factor import TwoFactorStatusResponse, VerifyTwoFactorResponse
from root.services import account_security
from shared.cache.rate_limit_core import RateLimiter, RateLimitExceeded
from shared.cache.rate_limit_deps import RateLimitDep
from shared.models.User import User
from shared.models.UserTOTP import UserTOTP
from shared.observability.logging import get_logger
from shared.security.activity import ensure_enabled, mark_active
from shared.security.auth import CurrentUser
from shared.security.jwt import (
    blacklist_token,
    create_jwt_token,
    verify_partial_jwt_token,
)
from shared.security.totp import require_totp_or_backup

logger = get_logger(__name__)
router = APIRouter(tags=["two-factor"])


# ── Auth step: verify TOTP with partial token ──────────────────────────────


_TOTP_LIMIT, _TOTP_WINDOW = 5, 300


def _per_user_limit(user_id: int) -> None:
    """5 codes per 5 minutes per account, on top of the per-IP limit: one
    partial token must not buy a guess per IP an attacker controls. Fails
    closed on a limiter outage: the limit is what stops TOTP guessing."""
    try:
        allowed, _remaining, retry_after = RateLimiter().check(
            f"2fa-user:{user_id}", _TOTP_LIMIT, _TOTP_WINDOW
        )
    except Exception as e:  # noqa: BLE001 — refused below, never silently
        logger.error("two_factor.rate_limiter_error", error=str(e))
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sign-in is temporarily unavailable",
        ) from e
    if not allowed:
        raise RateLimitExceeded(
            retry_after=retry_after, limit=_TOTP_LIMIT, reset_time=int(time.time()) + retry_after
        )


@router.post("/api/v1/auth/2fa/verify", response_model=VerifyTwoFactorResponse)
def verify_two_factor(
    request: Request,
    db: RootDB,
    _rate_limit: RateLimitDep,
    code: str = Form(...),
    authorization: str | None = Header(default=None),
):
    """
    Exchange a partial 2FA token + TOTP code for a full JWT.

    The ``Authorization: Bearer <partial_token>`` header must carry the
    short-lived token issued by the login/OTP/OAuth flow when 2FA is required.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing partial token",
        )

    partial_token = authorization.split(" ", 1)[1]
    secret_key = request.app.state.secret_key

    try:
        user_id = verify_partial_jwt_token(partial_token, secret_key)
    except _jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired 2FA token",
        ) from exc

    _per_user_limit(user_id)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    ensure_enabled(user)

    db_totp = db.query(UserTOTP).filter_by(user_id=user_id, enabled=True).first()
    if not db_totp:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="2FA is not enabled for this account",
        )

    require_totp_or_backup(db_totp, code.strip())
    db.commit()
    blacklist_token(partial_token, secret_key)  # the partial token is single-use

    token, exp_ms = create_jwt_token(
        user.id, secret_key, token_version=getattr(user, "token_version", 0)
    )
    mark_active(db, user.id)
    logger.info("two_factor.2fa_verified", user_id=user_id)
    return VerifyTwoFactorResponse(data=token, username=user.name, exp=exp_ms)


# ── Account: 2FA status ────────────────────────────────────────────────────


@router.get("/api/v1/users/me/2fa/status", response_model=TwoFactorStatusResponse)
def get_two_factor_status(user: CurrentUser, db: RootDB):
    """Return whether 2FA is enabled and how many backup codes remain."""
    enabled, remaining = account_security.two_factor_status(db, user.id)
    return TwoFactorStatusResponse(enabled=enabled, backup_codes_remaining=remaining)
