"""
Shared JWT token service.

Handles JWT token creation with configurable expiration.
Used by both Root API (login, OAuth) and Tenant API (SSO callback).

Token types:
  - Full JWT: standard auth token, includes ``tv`` (token_version) claim
  - Partial JWT: short-lived 2FA intermediate token, ``scope="2fa"`` claim
"""

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import cast

import jwt
from fastapi import HTTPException, status

_BLACKLIST_PREFIX = "tauto:jwt_blacklist:"
_PARTIAL_TOKEN_MINUTES = 5
_PARTIAL_SCOPE = "2fa"


def get_jwt_expiration_minutes() -> int:
    """Get JWT token lifetime from environment or default (180 min / 3 hours)."""
    return int(os.getenv("JWT_EXPIRATION_MINUTES", "180"))


def _pem(name: str) -> str:
    # Env files often carry a PEM on one line with literal "\n".
    return os.getenv(name, "").replace("\\n", "\n").strip()


def encode_token(payload: dict, secret_key: str) -> str:
    """Sign a Tauto JWT.

    With ``JWT_PRIVATE_KEY`` (Ed25519 PEM, root API only) tokens are EdDSA:
    the other APIs hold just ``JWT_PUBLIC_KEY``, so a secret leaked from one
    of them can verify tokens but never mint one. Without it (development),
    HS256 over SECRET_KEY.
    """
    private_key = _pem("JWT_PRIVATE_KEY")
    if private_key:
        return jwt.encode(payload, private_key, "EdDSA")
    return jwt.encode(payload, secret_key, "HS256")


def decode_token(token: str, secret_key: str) -> dict:
    """Verify a Tauto JWT. Once ``JWT_PUBLIC_KEY`` is set only EdDSA is
    accepted: an HS256 token signed with a leaked SECRET_KEY is refused."""
    public_key = _pem("JWT_PUBLIC_KEY")
    if public_key:
        return jwt.decode(token, public_key, algorithms=["EdDSA"])
    return jwt.decode(token, secret_key, algorithms=["HS256"])


def create_jwt_token(
    user_id: int, secret_key: str, token_version: int = 0, session_started_at: int | None = None
) -> tuple[str, int]:
    """Create a JWT token for the given user.

    Args:
        user_id: The user's database ID.
        secret_key: The secret key used to sign the token.
        token_version: The user's current token_version; included as the ``tv``
            claim so that password/email changes can invalidate all prior tokens.
        session_started_at: Epoch seconds of the sign-in this token continues,
            carried as ``sat`` through refreshes; ``None`` starts a new session.

    Returns:
        Tuple of (token_string, expiration_timestamp_ms).
    """
    expiration_minutes = get_jwt_expiration_minutes()
    # Must be tz-aware UTC: PyJWT encodes a datetime "exp" via timegm(utctimetuple()),
    # which treats a naive datetime's wall-clock as if it were already UTC. A naive
    # datetime.now() (local time) would make the token's real expiry drift from
    # exp_ms below by the host's UTC offset.
    exp = datetime.now(UTC) + timedelta(minutes=expiration_minutes)
    jti = uuid.uuid4().hex
    token = encode_token(
        {
            "id": user_id,
            "exp": exp,
            "jti": jti,
            "tv": token_version,
            "sat": session_started_at or int(datetime.now(UTC).timestamp()),
        },
        secret_key,
    )
    exp_ms = int(exp.timestamp() * 1000)
    return token, exp_ms


# ── Partial token (2FA intermediate) ──────────────────────────────────────


def create_partial_jwt_token(user_id: int, secret_key: str) -> tuple[str, int]:
    """Create a short-lived partial JWT used during the 2FA challenge step.

    The token has a ``scope="2fa"`` claim and a 5-minute lifetime.
    The frontend sends it back alongside the TOTP code to ``POST /auth/2fa/verify``.

    Returns:
        Tuple of (token_string, expiration_timestamp_ms).
    """
    exp = datetime.now(UTC) + timedelta(minutes=_PARTIAL_TOKEN_MINUTES)
    jti = uuid.uuid4().hex
    token = encode_token(
        {"id": user_id, "exp": exp, "jti": jti, "scope": _PARTIAL_SCOPE}, secret_key
    )
    return token, int(exp.timestamp() * 1000)


def verify_partial_jwt_token(token_str: str, secret_key: str) -> int:
    """Decode and validate a partial 2FA token.

    Returns the user_id on success.
    Raises ``jwt.InvalidTokenError`` on failure (wrong scope, expiry, bad sig).
    """
    data = decode_token(token_str, secret_key)
    if data.get("scope") != _PARTIAL_SCOPE:
        raise jwt.InvalidTokenError("Token scope is not '2fa'")
    # Single use: the verify route blacklists it once exchanged.
    if is_token_blacklisted(data.get("jti")):
        raise jwt.InvalidTokenError("Partial token already used")
    user_id = data.get("id")
    if not isinstance(user_id, int):
        raise jwt.InvalidTokenError("Missing user id in partial token")
    return user_id


def session_max_age_seconds() -> int:
    """How long a sign-in lasts at most, however often its token is refreshed."""
    return int(os.getenv("SESSION_MAX_AGE_HOURS", "168")) * 3600


def session_started_at(token_str: str, secret_key: str) -> int | None:
    """The sign-in time (``sat``) a session token carries; None when the token
    is invalid or has none. Refresh refuses then: defaulting to "now" would
    restart the absolute session lifetime."""
    try:
        data = decode_token(token_str, secret_key)
    except jwt.InvalidTokenError:
        return None
    sat = data.get("sat")
    return int(sat) if sat and "scope" not in data else None


def blacklist_token(token_str: str, secret_key: str, *, grace_seconds: int = 0) -> bool:
    """Add a JWT to the blacklist in Redis so it cannot be reused after logout.

    The key TTL is set to the token's remaining lifetime so that the blacklist
    entry is automatically cleaned up when the token would have expired anyway.
    Returns True on success, False if the token is already expired or Redis
    is unavailable.
    """
    try:
        data = decode_token(token_str, secret_key)
    except jwt.ExpiredSignatureError:
        # Token already expired — no need to blacklist
        return True
    except jwt.InvalidTokenError:
        return False

    jti = data.get("jti")
    if not jti:
        # Legacy tokens without JTI — cannot blacklist by JTI
        return False
    revoke_at = datetime.now(UTC).timestamp() + grace_seconds if grace_seconds else None
    return blacklist_jti(jti, data.get("exp", 0), revoke_at=revoke_at)


def blacklist_jti(jti: str, exp_ts: float, *, revoke_at: float | None = None) -> bool:
    """Blacklist *jti* until *exp_ts* (epoch seconds), when the token dies anyway.

    *revoke_at* delays the revocation (a refreshed token stays usable for the
    requests already in flight); the stored value is that time, and the
    legacy value ``"1"`` reads as "revoked since 1970".

    Returns False only if Redis is unavailable.
    """
    remaining_seconds = max(0, int(exp_ts - datetime.now().timestamp()))
    if remaining_seconds <= 0:
        return True

    try:
        from redis import Redis

        from shared.cache.client import RedisManager

        redis = Redis(connection_pool=RedisManager.get_pool())
        key = f"{_BLACKLIST_PREFIX}{jti}"
        redis.setex(key, remaining_seconds, str(revoke_at or 1))
        return True
    except Exception:
        return False


def is_token_blacklisted(jti: str | None) -> bool:
    """Return True if the given JTI has been blacklisted."""
    if not jti:
        return False
    try:
        from redis import Redis

        from shared.cache.client import RedisManager

        redis = Redis(connection_pool=RedisManager.get_pool())
        revoke_at = cast(bytes | str | None, redis.get(f"{_BLACKLIST_PREFIX}{jti}"))
    except Exception as e:
        # Fail closed: a revoked token (logout, single-use 2FA token) must
        # not work again just because Redis is unreachable.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is temporarily unavailable",
        ) from e
    return revoke_at is not None and float(revoke_at) <= datetime.now(UTC).timestamp()
