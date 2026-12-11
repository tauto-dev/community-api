"""
Redis-backed OTP (One-Time Password) service.

OTP keys are namespaced by purpose and a hash of the email address:
  tauto:otp:{purpose}:{sha256(email)[:16]}

The stored payload is a JSON object:
  {
    "code": "123456",
    "user_id": 42,          # optional — set when the user is known at send time
    "extra": {},            # arbitrary context (e.g., pending new email)
    "attempts": 0
  }

A separate cooldown key prevents code flooding:
  tauto:otp_cooldown:{purpose}:{sha256(email)[:16]}

Environment variables:
  OTP_TTL_SECONDS      — code lifetime in seconds (default: 600 = 10 minutes)
  OTP_MAX_ATTEMPTS     — failed verifications before invalidation (default: 3)
  OTP_COOLDOWN_SECONDS — minimum seconds between code requests (default: 60)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from typing import Any, cast

from shared.cache.client import get_redis
from shared.observability.logging import get_logger

logger = get_logger(__name__)

_OTP_PREFIX = "tauto:otp"
_COOLDOWN_PREFIX = "tauto:otp_cooldown"
_TTL = int(os.getenv("OTP_TTL_SECONDS", "600"))
_MAX_ATTEMPTS = int(os.getenv("OTP_MAX_ATTEMPTS", "3"))
_COOLDOWN = int(os.getenv("OTP_COOLDOWN_SECONDS", "60"))


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _attempts_key(code_key: str) -> str:
    return f"{code_key}:attempts"


def _key(purpose: str, email: str) -> str:
    email_hash = hashlib.sha256(email.lower().encode()).hexdigest()[:16]
    return f"{_OTP_PREFIX}:{purpose}:{email_hash}"


def _cooldown_key(purpose: str, email: str) -> str:
    email_hash = hashlib.sha256(email.lower().encode()).hexdigest()[:16]
    return f"{_COOLDOWN_PREFIX}:{purpose}:{email_hash}"


def _generate_code() -> str:
    """Return a cryptographically-random 6-digit string."""
    return f"{secrets.randbelow(1_000_000):06d}"


# Compare-and-delete: only consume the code if it is still the exact value we
# read. Without this, two concurrent requests carrying the same correct code
# both pass the GET and both succeed — a single-use code used twice.
_CONSUME_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then return redis.call("DEL", KEYS[1]) else return 0 end
"""

_consume_script = None
_consume_script_client = None


def _consume(redis, key: str, expected: str | bytes) -> int:
    """Atomically delete *key* iff it still holds *expected*. Returns 1 or 0.

    The Redis client is created lazily (and swapped in tests), so the script is
    registered once per client rather than at import time.
    """
    global _consume_script, _consume_script_client
    if _consume_script is None or _consume_script_client is not redis:
        _consume_script = redis.register_script(_CONSUME_LUA)
        _consume_script_client = redis
    return int(_consume_script(keys=[key], args=[expected]))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def otp_login_enabled() -> bool:
    """Sign-in with an emailed code (customer app and admin console)."""
    return os.getenv("OTP_AUTH_ENABLED", "false").lower() in ("1", "true", "yes")


def generate_otp(
    purpose: str,
    email: str,
    *,
    user_id: int | None = None,
    extra: dict[str, Any] | None = None,
    bypass_cooldown: bool = False,
) -> str:
    """
    Generate and store a new OTP.

    Enforces a per-(purpose, email) cooldown to prevent code flooding.
    Raises ValueError if called within OTP_COOLDOWN_SECONDS of the last request.

    Any previously stored code for the same (purpose, email) pair is
    replaced atomically after the cooldown window.

    Returns the plaintext code (to be sent via email).
    """
    redis = get_redis()
    cooldown_key = _cooldown_key(purpose, email)

    # Claim the cooldown window atomically: SET NX is the check *and* the write,
    # so two concurrent requests cannot both observe "no cooldown" and both send.
    if bypass_cooldown:
        redis.set(cooldown_key, "1", ex=_COOLDOWN)
    elif not redis.set(cooldown_key, "1", ex=_COOLDOWN, nx=True):
        remaining = redis.ttl(cooldown_key)
        raise ValueError(
            f"Please wait {remaining} second{'s' if remaining != 1 else ''} before requesting a new code."
        )

    code = _generate_code()
    payload = {
        "code": code,
        "user_id": user_id,
        "extra": extra or {},
        "attempts": 0,
    }

    # Cooldown was already written above; only the code itself is left to store.
    redis.setex(_key(purpose, email), _TTL, json.dumps(payload))
    redis.delete(_attempts_key(_key(purpose, email)))  # a new code gets fresh tries

    logger.debug(
        "otp.otp_generated", purpose=purpose, email_hash=_key(purpose, email).split(":")[-1]
    )
    return code


def verify_otp(purpose: str, email: str, code: str) -> dict[str, Any]:
    """
    Verify an OTP code.

    On success returns the stored payload dict and deletes the key (single-use).
    On failure raises ValueError with a descriptive message.
    Invalidates the key after OTP_MAX_ATTEMPTS failed attempts.
    """
    redis = get_redis()
    key = _key(purpose, email)
    raw = redis.get(key)

    if raw is None:
        raise ValueError("Code not found or expired")

    if isinstance(raw, bytes):
        raw_text = raw.decode("utf-8")
    elif isinstance(raw, str):
        raw_text = raw
    else:
        raise ValueError("Code payload has invalid format")

    payload: dict[str, Any] = json.loads(raw_text)

    # Count this guess before comparing, with an atomic INCR: parallel
    # guesses each get their own number, so they can't all see "0 tries
    # used" (a read-check-write on the payload let them).
    attempts_key = _attempts_key(key)
    attempts = cast(int, redis.incr(attempts_key))
    if attempts == 1:
        redis.expire(attempts_key, max(cast(int, redis.ttl(key)), 1))
    if attempts > _MAX_ATTEMPTS:
        redis.delete(key, attempts_key)
        raise ValueError("Too many failed attempts — please request a new code")

    stored_code: str = payload["code"]
    # Constant-time comparison to prevent timing attacks
    if not hmac.compare_digest(stored_code, code.strip()):
        if attempts >= _MAX_ATTEMPTS:
            redis.delete(key, attempts_key)
            raise ValueError("Too many failed attempts — please request a new code")
        remaining = _MAX_ATTEMPTS - attempts
        raise ValueError(
            f"Invalid code — {remaining} attempt{'s' if remaining != 1 else ''} remaining"
        )

    # Success — consume atomically. A plain DELETE would let a concurrent
    # request that already passed the GET above succeed on the same code.
    if not _consume(redis, key, raw):
        raise ValueError("Code not found or expired")
    redis.delete(attempts_key)

    logger.debug("otp.otp_verified", purpose=purpose)
    return payload


def invalidate_otp(purpose: str, email: str) -> None:
    """Explicitly invalidate an OTP and its cooldown key (e.g., on account deletion)."""
    redis = get_redis()
    pipe = redis.pipeline()
    pipe.delete(_key(purpose, email))
    pipe.delete(_cooldown_key(purpose, email))
    pipe.execute()


def get_otp_cooldown_remaining(purpose: str, email: str) -> int:
    """Return seconds remaining in the resend cooldown, or 0 if not in cooldown."""
    ttl = cast(int, get_redis().ttl(_cooldown_key(purpose, email)))
    return max(0, ttl)
