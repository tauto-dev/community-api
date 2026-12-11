"""
TOTP (Time-Based One-Time Password) service.

Wraps pyotp for TOTP secret generation, QR code creation, code
verification, and backup code management.

Environment variables:
  TOTP_ISSUER  — issuer name shown in authenticator apps (default: Tauto)
"""

from __future__ import annotations

import base64
import io
import os
import secrets

import bcrypt as raw_bcrypt
import pyotp
import qrcode
from redis.exceptions import RedisError

from shared.cache.client import get_redis

_ISSUER = os.getenv("TOTP_ISSUER", "Tauto")
_BACKUP_CODE_COUNT = 8
# Allow ±1 interval (30 s) to tolerate client/server clock skew
_VALID_WINDOW = 1
# A code stays valid for up to three 30 s steps with that window; remember a
# used one at least that long.
_USED_CODE_TTL = 90


# ── Secret generation ──────────────────────────────────────────────────────


def generate_totp_secret() -> str:
    """Return a new random base-32 TOTP secret."""
    return pyotp.random_base32()


# ── Provisioning URI & QR code ─────────────────────────────────────────────


def get_provisioning_uri(email: str, secret: str) -> str:
    """Return the otpauth:// URI used by authenticator apps."""
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=_ISSUER)


def get_qr_data_url(uri: str) -> str:
    """Render the provisioning URI as a base64 PNG data URL for the frontend."""
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"data:image/png;base64,{b64}"


# ── Code verification ──────────────────────────────────────────────────────


def verify_totp_code(secret: str, code: str) -> bool:
    """Verify a 6-digit TOTP code.  Tolerates ±1 interval (30 s) clock skew."""
    if not code or not secret:
        return False
    return pyotp.TOTP(secret).verify(code, valid_window=_VALID_WINDOW)


def accept_totp_code(db_totp, code: str) -> bool:
    """``verify_totp_code``, then mark the code used so it cannot be replayed.

    Fails closed: without Redis there is no replay guard, so the caller gets a
    503 rather than an unguarded sign-in (the sign-in rate limits do the same).
    """
    if not verify_totp_code(db_totp.secret, code):
        return False
    try:
        fresh = get_redis().set(
            f"tauto:totp_used:{db_totp.user_id}:{code}", "1", nx=True, ex=_USED_CODE_TTL
        )
    except RedisError as exc:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Temporarily unavailable, please retry shortly",
        ) from exc
    return bool(fresh)


# ── Backup codes ───────────────────────────────────────────────────────────


def generate_backup_codes(n: int = _BACKUP_CODE_COUNT) -> tuple[list[str], list[str]]:
    """Generate *n* one-time backup codes.

    Returns:
        plaintext_codes — shown to the user once; never stored in plaintext
        hashed_codes    — bcrypt hashes; stored in the DB
    """
    plaintext: list[str] = []
    hashed: list[str] = []
    for _ in range(n):
        code = secrets.token_hex(5).upper()  # 10 hex chars, e.g. "A1B2C3D4E5"
        plaintext.append(code)
        hashed.append(raw_bcrypt.hashpw(code.encode("utf-8"), raw_bcrypt.gensalt()).decode("utf-8"))
    return plaintext, hashed


def verify_backup_code(hashed_codes: list[str], submitted: str) -> int | None:
    """Check *submitted* against each stored hash.

    Returns the index of the matched code (so the caller can remove it),
    or None if no match found.
    """
    if not submitted:
        return None
    code = submitted.strip().upper()
    for i, h in enumerate(hashed_codes):
        try:
            if raw_bcrypt.checkpw(code.encode("utf-8"), h.encode("utf-8")):
                return i
        except Exception:
            continue
    return None


# ── Sign-in step ───────────────────────────────────────────────────────────


def require_totp_or_backup(db_totp, code: str) -> None:
    """Raise 401 unless *code* is the current TOTP or an unused backup code.

    A matching backup code is consumed (single use); the caller commits. A
    TOTP code is single use too, for as long as it would stay valid.
    """
    from fastapi import HTTPException, status

    if accept_totp_code(db_totp, code):
        return

    codes = db_totp.backup_codes
    idx = verify_backup_code(codes, code)
    if idx is not None:
        codes.pop(idx)
        db_totp.backup_codes = codes
        return

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication code",
    )
