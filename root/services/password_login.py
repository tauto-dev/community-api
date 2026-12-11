"""Email + password credential check, shared by the public and admin logins."""

import hashlib
import os
from typing import cast

import bcrypt as raw_bcrypt
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from root.services.audit_events import record_sign_in
from shared.cache.client import get_redis
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.passwords import (
    BCRYPT_MAX_BYTES,
    hash_password,
    needs_rehash,
    verify_password,
)

logger = get_logger(__name__)


def record_auth_event(event: str) -> None:
    """Increment the auth events counter. Never raises."""
    try:
        from shared.observability.metrics import counter

        counter("tauto_auth_events_total", "Total authentication events").add(1, {"event": event})
    except Exception:
        pass


# Failed passwords per email, whatever IP they come from: per-IP limits alone
# let a botnet guess one account from many addresses. Password login only, so
# email-code and Google/GitHub sign-in still work and nobody can lock a victim out.
_FAIL_LIMIT = int(os.getenv("PASSWORD_FAILURES_PER_EMAIL", "20"))
_FAIL_WINDOW = int(os.getenv("PASSWORD_FAILURES_WINDOW_SECONDS", "900"))


def _fail_key(email: str) -> str:
    return f"tauto:pwfail:{hashlib.sha256(email.encode()).hexdigest()[:16]}"


def _guard_email(email: str) -> None:
    """Refuse before checking the password once this email failed too often."""
    try:
        failures = int(cast(str | None, get_redis().get(_fail_key(email))) or 0)
    except Exception as e:  # noqa: BLE001 — fail closed, like the other sign-in limits
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sign-in is temporarily unavailable",
        ) from e
    if failures >= _FAIL_LIMIT:
        record_auth_event("login_throttled_email")
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts for this account. Try again later, or sign in with an email code.",
        )


def _count_failure(email: str) -> None:
    try:
        redis = get_redis()
        key = _fail_key(email)
        if redis.incr(key) == 1:
            redis.expire(key, _FAIL_WINDOW)
    except Exception:  # noqa: BLE001 — the guard above already fails closed
        logger.exception("auth.password_failure_count_failed")


def _invalid() -> HTTPException:
    record_auth_event("login_failure")
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")


def authenticate_password(db: Session, email: str, password: str, client_ip: str | None) -> User:
    """Return the user whose credentials these are, or raise a generic 401.

    Unknown email, password-less (OAuth/OTP-only) account and wrong password are
    indistinguishable to the caller. A legacy hash is upgraded to bcrypt on success.
    """
    _guard_email(email)
    user = db.query(User).filter_by(email=email).first()

    if not user:
        # Dummy hash keeps the timing of an unknown email close to a real check.
        raw_bcrypt.hashpw(b"dummy_password_for_timing", raw_bcrypt.gensalt())
        logger.warning("auth.login_attempt_non_existent_email", email=email, client_ip=client_ip)
        _count_failure(email)
        raise _invalid()

    # NULL means no local credential (OAuth/OTP-only).
    stored = user.password
    if stored is None:
        logger.warning("auth.password_login_attempt_passwordless_user", email=email)
        raise _invalid()

    if not verify_password(password, stored):
        logger.warning("auth.failed_login_attempt_ip", email=email, client_ip=client_ip)
        _count_failure(email)
        record_sign_in(db, user, "password", client_ip, failed=True)
        raise _invalid()

    try:
        get_redis().delete(_fail_key(email))
    except Exception:  # noqa: BLE001 — leftovers expire with the window
        logger.exception("auth.password_failure_reset_failed")

    # The plaintext is known only now: upgrade a legacy hash to bcrypt.
    # Best-effort — a failed upgrade must not fail a correct login.
    if needs_rehash(stored) and len(password.encode("utf-8")) <= BCRYPT_MAX_BYTES:
        try:
            user.password = hash_password(password)
            db.commit()
        except Exception:
            db.rollback()
            logger.warning("auth.password_rehash_failed", user=user.id)

    return user
