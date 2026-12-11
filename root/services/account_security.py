"""Password and two-factor changes for a signed-in user.

Shared by the customer API (``root/routes/v1/account*.py``, ``two_factor*.py``)
and the admin console API (``admin/routes/account.py``): the same rules apply
whichever app the user changes their own account from. Errors are
``HTTPException`` with the messages the routes have always returned.
"""

from __future__ import annotations

import os

import bcrypt as raw_bcrypt
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from shared.email.service import send_otp_password_change_email
from shared.models.APIToken import APIToken
from shared.models.User import User
from shared.models.UserTOTP import UserTOTP
from shared.observability.logging import get_logger
from shared.security.otp import generate_otp, verify_otp
from shared.security.passwords import verify_password
from shared.security.totp import (
    accept_totp_code,
    generate_backup_codes,
    generate_totp_secret,
    get_provisioning_uri,
    get_qr_data_url,
    require_totp_or_backup,
    verify_totp_code,
)
from shared.security.user_sessions import end_sessions

logger = get_logger(__name__)

PURPOSE_PASSWORD = "password_change"
PURPOSE_SET_PASSWORD = "set_password"
PURPOSE_EMAIL = "email_change"

_MAX_BCRYPT_BYTES = 72
_NO_LOCAL_PASSWORD = (
    "Your account was created via an external identity provider and does not "
    "have a local password. Use 'Set password' to create one."
)
CODE_SENT = "A verification code has been sent to your email address."


def _check_new_password(new_password: str) -> None:
    """Length rules; *new_password* is already stripped of hidden whitespace."""
    min_pw = int(os.getenv("PASSWORD_MIN_LENGTH", "8"))
    max_pw = int(os.getenv("PASSWORD_MAX_LENGTH", "128"))
    if len(new_password) < min_pw or len(new_password) > max_pw:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Password must be between {min_pw} and {max_pw} characters",
        )


def _check_bcrypt_bytes(new_password: str) -> bytes:
    try:
        pw_bytes = new_password.encode("utf-8")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid password encoding"
        ) from exc
    if len(pw_bytes) > _MAX_BCRYPT_BYTES:
        # A user-facing 422 instead of letting bcrypt raise a 500
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Password is too long for server hashing (max {_MAX_BCRYPT_BYTES} bytes when "
                "encoded in UTF-8). Shorten the password or remove multi-byte characters."
            ),
        )
    return pw_bytes


def _hash_new_password(user_id: int, new_password: str) -> str:
    pw_bytes = _check_bcrypt_bytes(new_password)
    try:
        return raw_bcrypt.hashpw(pw_bytes, raw_bcrypt.gensalt()).decode("utf-8")
    except Exception as exc:
        logger.exception("account.unexpected_error_while_hashing_password", user=user_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal error"
        ) from exc


def _load(db: Session, user_id: int) -> User:
    db_user = db.query(User).filter_by(id=user_id).first()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return db_user


def _send_password_code(db_user: User, purpose: str, new_hash: str) -> None:
    try:
        code = generate_otp(
            purpose, db_user.email, user_id=db_user.id, extra={"new_password_hash": new_hash}
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    if not send_otp_password_change_email(to=db_user.email, code=code):
        logger.warning("account.password_otp_email_delivery", user_id=db_user.id, purpose=purpose)


def request_password_change(
    db: Session, user_id: int, current_password: str, new_password: str
) -> None:
    """Step 1 (accounts with a local password): check the current password,
    then email a code that confirms the change."""
    new_password = new_password.strip()
    _check_new_password(new_password)
    db_user = _load(db, user_id)
    if not db_user.has_local_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_NO_LOCAL_PASSWORD,
        )
    if not verify_password(current_password, db_user.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect"
        )
    _send_password_code(db_user, PURPOSE_PASSWORD, _hash_new_password(user_id, new_password))


def request_set_password(db: Session, user_id: int, new_password: str) -> None:
    """Step 1 (OAuth-only accounts): email a code that confirms the new local password."""
    new_password = new_password.strip()
    _check_new_password(new_password)
    db_user = _load(db, user_id)
    if db_user.has_local_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Your account already has a local password. Use 'Change password' instead.",
        )
    _send_password_code(db_user, PURPOSE_SET_PASSWORD, _hash_new_password(user_id, new_password))


def confirm_password(db: Session, user_id: int, purpose: str, code: str) -> User:
    """Step 2: check the emailed code and apply the password it was issued for.
    Bumps the token version, so every existing session of the user ends."""
    db_user = _load(db, user_id)
    try:
        payload = verify_otp(purpose, db_user.email, code.strip())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    new_hash = payload.get("extra", {}).get("new_password_hash")
    if not new_hash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Session expired — please start over",
        )
    db_user.password = new_hash
    db_user.token_version = (db_user.token_version or 0) + 1  # Invalidate prior JWTs
    # API tokens and MCP grants too: a password is changed to lock someone out,
    # and a token they minted would otherwise keep working. The owner creates
    # new ones afterwards.
    revoked = db.query(APIToken).filter_by(user_id=user_id, is_active=True)
    revoked_count = revoked.update({"is_active": False})
    db.commit()
    logger.info(
        "account.password_set", user_id=user_id, purpose=purpose, tokens_revoked=revoked_count
    )
    return db_user


def change_password_now(
    db: Session, user_id: int, current_password: str, new_password: str, totp_code: str | None
) -> User:
    """Community: no email, so the change applies at once. Needs the current
    password and, when 2FA is on, a valid code. Ends every session."""
    new_password = new_password.strip()
    db_user = _load(db, user_id)
    if not db_user.has_local_password:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_NO_LOCAL_PASSWORD)
    if not verify_password(current_password, db_user.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect"
        )
    db_totp = db.query(UserTOTP).filter_by(user_id=user_id, enabled=True).first()
    if db_totp:
        if not totp_code:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication code required"
            )
        require_totp_or_backup(db_totp, totp_code.strip())
    _check_new_password(new_password)
    db_user.password = _hash_new_password(user_id, new_password)
    end_sessions(db, user_id)
    db.commit()
    logger.info("account.password_set", user_id=user_id, purpose="community_change")
    return db_user


# ── Two-factor ────────────────────────────────────────────────────────────


def two_factor_status(db: Session, user_id: int) -> tuple[bool, int]:
    """``(enabled, backup codes remaining)``."""
    db_totp = db.query(UserTOTP).filter_by(user_id=user_id).first()
    if not db_totp or not db_totp.enabled:
        return False, 0
    return True, db_totp.backup_codes_remaining


def setup_two_factor(db: Session, user: User) -> tuple[str, str]:
    """Store a new, not yet enabled secret; return ``(qr data URL, secret)``.
    Calling it again replaces an unconfirmed secret, never an enabled one:
    that would switch 2FA off without a code."""
    db_totp = db.query(UserTOTP).filter_by(user_id=user.id).first()
    if db_totp and db_totp.enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="2FA is already enabled"
        )
    secret = generate_totp_secret()
    if db_totp is None:
        db_totp = UserTOTP(user_id=user.id, _secret_encrypted="", enabled=False)
        db.add(db_totp)
    db_totp.secret = secret
    db_totp.enabled = False
    db_totp.backup_codes = []
    db.commit()
    logger.info("two_factor.2fa_setup_initiated", user_id=user.id)
    return get_qr_data_url(get_provisioning_uri(user.email, secret)), secret


def enable_two_factor(db: Session, user_id: int, code: str) -> list[str]:
    """Confirm the first code; return the plaintext backup codes (shown once)."""
    db_totp = db.query(UserTOTP).filter_by(user_id=user_id).first()
    if not db_totp:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Call /setup first to generate a secret"
        )
    if db_totp.enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="2FA is already enabled"
        )
    if not verify_totp_code(db_totp.secret, code.strip()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid TOTP code — check your authenticator and try again",
        )
    plaintext_codes, hashed_codes = generate_backup_codes()
    db_totp.enabled = True
    db_totp.backup_codes = hashed_codes
    db.commit()
    logger.info("two_factor.2fa_enabled", user_id=user_id)
    return plaintext_codes


def _enabled_totp(db: Session, user_id: int) -> UserTOTP:
    db_totp = db.query(UserTOTP).filter_by(user_id=user_id, enabled=True).first()
    if not db_totp:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="2FA is not currently enabled"
        )
    return db_totp


def disable_two_factor(db: Session, user_id: int, code: str) -> User:
    """Needs a valid authenticator or backup code. Bumps the token version:
    sessions opened under 2FA must not outlive it (the caller re-issues the
    current session's token)."""
    db_totp = _enabled_totp(db, user_id)
    require_totp_or_backup(db_totp, code.strip())
    db.delete(db_totp)
    db_user = _load(db, user_id)
    db_user.token_version = (db_user.token_version or 0) + 1
    db.commit()
    logger.info("two_factor.2fa_disabled", user_id=user_id)
    return db_user


def regenerate_backup_codes(db: Session, user_id: int, code: str) -> list[str]:
    """Needs a valid authenticator code; the old backup codes stop working."""
    db_totp = _enabled_totp(db, user_id)
    if not accept_totp_code(db_totp, code.strip()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid TOTP code")
    plaintext_codes, hashed_codes = generate_backup_codes()
    db_totp.backup_codes = hashed_codes
    db.commit()
    logger.info("two_factor.backup_codes_regenerated", user_id=user_id)
    return plaintext_codes
