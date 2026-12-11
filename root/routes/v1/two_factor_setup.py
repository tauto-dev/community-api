"""Enrolling in, disabling and managing two-factor authentication."""

from __future__ import annotations

from fastapi import APIRouter, Form, Request

from root.dependencies import RootDB
from root.schemas.two_factor import (
    TwoFactorDisableResponse,
    TwoFactorEnableResponse,
    TwoFactorSetupResponse,
)
from root.services import account_security
from shared.cache.rate_limit_deps import RateLimitDep
from shared.security.auth import CurrentUser
from shared.security.jwt import create_jwt_token, session_started_at

router = APIRouter(tags=["two-factor"])


# ── Account: setup (generate secret) ──────────────────────────────────────


@router.post("/api/v1/users/me/2fa/setup", response_model=TwoFactorSetupResponse)
def setup_two_factor(
    user: CurrentUser,
    db: RootDB,
    _rate_limit: RateLimitDep,
):
    """
    Generate a new TOTP secret and return a QR data URL.

    The secret is stored immediately but ``enabled=False`` until the first
    TOTP code is confirmed via ``/enable``.  Calling setup again replaces
    any existing unconfirmed secret.
    """
    qr, secret = account_security.setup_two_factor(db, user)
    return TwoFactorSetupResponse(qr_data_url=qr, secret=secret)


# ── Account: enable (confirm first code) ──────────────────────────────────


@router.post("/api/v1/users/me/2fa/enable", response_model=TwoFactorEnableResponse)
def enable_two_factor(
    user: CurrentUser,
    db: RootDB,
    _rate_limit: RateLimitDep,
    code: str = Form(...),
):
    """
    Confirm the first TOTP code to activate 2FA.

    Returns the plaintext backup codes — shown exactly once.
    The user must save them before leaving this screen.
    """
    codes = account_security.enable_two_factor(db, user.id, code)
    return TwoFactorEnableResponse(
        message="Two-factor authentication is now active", backup_codes=codes
    )


# ── Account: disable ──────────────────────────────────────────────────────


@router.post("/api/v1/users/me/2fa/disable", response_model=TwoFactorDisableResponse)
def disable_two_factor(
    request: Request,
    user: CurrentUser,
    db: RootDB,
    _rate_limit: RateLimitDep,
    code: str = Form(...),
):
    """
    Disable 2FA.  Requires a valid TOTP code or backup code to confirm intent.
    """
    db_user = account_security.disable_two_factor(db, user.id, code)
    message = "Two-factor authentication has been disabled"
    # Other sessions end (token version bumped). This one carries on with a
    # new token, keeping its sign-in time; never for an API token caller,
    # which must not turn into a session.
    authorization = request.headers.get("Authorization", "")
    old_token = authorization[7:] if authorization.startswith("Bearer ") else ""
    secret_key = request.app.state.secret_key
    if not old_token or old_token.startswith("tauto_"):
        return TwoFactorDisableResponse(message=message)
    token, exp_ms = create_jwt_token(
        db_user.id,
        secret_key,
        token_version=db_user.token_version,
        session_started_at=session_started_at(old_token, secret_key),
    )
    return TwoFactorDisableResponse(message=message, token=token, username=db_user.name, exp=exp_ms)


# ── Account: regenerate backup codes ──────────────────────────────────────


@router.post(
    "/api/v1/users/me/2fa/backup-codes/regenerate",
    response_model=TwoFactorEnableResponse,
)
def regenerate_backup_codes(
    user: CurrentUser,
    db: RootDB,
    _rate_limit: RateLimitDep,
    code: str = Form(...),
):
    """
    Regenerate backup codes.  Requires a valid TOTP code.
    Returns the new plaintext codes — shown exactly once.
    """
    codes = account_security.regenerate_backup_codes(db, user.id, code)
    return TwoFactorEnableResponse(
        message="Backup codes regenerated — save these now", backup_codes=codes
    )
