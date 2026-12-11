"""Encrypted storage of OIDC refresh tokens and id-token hints (for SSO logout)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from redis.exceptions import RedisError

from shared.cache.client import RedisManager
from shared.crypto.fernet import namespace_cipher
from shared.observability.logging import get_logger

logger = get_logger(__name__)


# ── Constants ────────────────────────────────────────────────────

# Default refresh token TTL (30 days).
_DEFAULT_REFRESH_TTL = 30 * 24 * 3600


# Redis key prefixes
_REFRESH_PREFIX = "tauto:sso_refresh:"


_ID_TOKEN_PREFIX = "tauto:sso_id_token:"


# ══════════════════════════════════════════════════════════════════
#  Refresh token management (Redis, Fernet-encrypted)
# ══════════════════════════════════════════════════════════════════


def store_refresh_token(
    user_id: int, namespace: str, connection_id: int, refresh_token: str
) -> bool:
    """Encrypt and store an OIDC refresh token in Redis."""
    if not refresh_token:
        return False
    try:
        cipher = namespace_cipher(namespace)  # the token belongs to this namespace's IdP
        encrypted = cipher.encrypt(refresh_token.encode()).decode()
        key = f"{_REFRESH_PREFIX}{user_id}:{namespace}:{connection_id}"
        data = json.dumps(
            {
                "token": encrypted,
                "namespace": namespace,
                "connection_id": connection_id,
                "stored_at": datetime.now(UTC).isoformat(),
            }
        )
        from redis import Redis

        redis = Redis(connection_pool=RedisManager.get_pool())
        redis.setex(key, _DEFAULT_REFRESH_TTL, data)
        return True
    except (RedisError, Exception):
        logger.exception("sso.failed_store_oidc_refresh_token", user=user_id)
        return False


def get_refresh_token(user_id: int, namespace: str, connection_id: int) -> str | None:
    """Retrieve and decrypt a stored OIDC refresh token."""
    try:
        key = f"{_REFRESH_PREFIX}{user_id}:{namespace}:{connection_id}"
        from redis import Redis

        redis = Redis(connection_pool=RedisManager.get_pool())
        raw = redis.get(key)
        if not raw:
            return None
        data = json.loads(raw)  # type: ignore[arg-type]
        cipher = namespace_cipher(namespace)  # the token belongs to this namespace's IdP
        return cipher.decrypt(data["token"].encode()).decode()
    except (RedisError, Exception):
        logger.exception("sso.failed_retrieve_oidc_refresh_token", user=user_id)
        return None


def delete_refresh_token(user_id: int, namespace: str, connection_id: int) -> bool:
    """Delete a stored OIDC refresh token."""
    try:
        key = f"{_REFRESH_PREFIX}{user_id}:{namespace}:{connection_id}"
        from redis import Redis

        redis = Redis(connection_pool=RedisManager.get_pool())
        return bool(redis.delete(key))
    except (RedisError, Exception):
        logger.exception("sso.failed_delete_oidc_refresh_token", user=user_id)
        return False


def delete_all_refresh_tokens_for_user(user_id: int) -> int:
    """Delete all OIDC refresh tokens for a user across all namespaces."""
    try:
        from redis import Redis

        redis = Redis(connection_pool=RedisManager.get_pool())
        pattern = f"{_REFRESH_PREFIX}{user_id}:*"
        keys = list(redis.scan_iter(match=pattern, count=100))
        if keys:
            return redis.delete(*keys)  # type: ignore[return-value]
        return 0
    except (RedisError, Exception):
        logger.exception("sso.failed_bulk_delete_refresh_tokens", user=user_id)
        return 0


def store_id_token_hint(
    user_id: int,
    namespace: str,
    connection_id: int,
    id_token: str,
    end_session_endpoint: str | None = None,
) -> bool:
    """Store an OIDC ``id_token`` (raw JWT) for use as ``id_token_hint`` on logout.

    Also stores the IdP's ``end_session_endpoint`` so it is available without an
    extra discovery-document fetch at logout time.
    """
    if not id_token:
        return False
    try:
        key = f"{_ID_TOKEN_PREFIX}{user_id}:{namespace}:{connection_id}"
        data = json.dumps(
            {
                "id_token": id_token,
                "end_session_endpoint": end_session_endpoint or "",
                "stored_at": datetime.now(UTC).isoformat(),
            }
        )
        from redis import Redis

        redis = Redis(connection_pool=RedisManager.get_pool())
        redis.setex(key, _DEFAULT_REFRESH_TTL, data)
        return True
    except (RedisError, Exception):
        logger.exception("sso.failed_store_oidc_id_token", user=user_id)
        return False


def get_id_token_hint(
    user_id: int,
    namespace: str,
    connection_id: int,
) -> tuple[str | None, str | None]:
    """Return ``(id_token_hint, end_session_endpoint)`` for the given user+connection.

    Both values may be ``None`` if not stored or Redis is unavailable.
    """
    try:
        key = f"{_ID_TOKEN_PREFIX}{user_id}:{namespace}:{connection_id}"
        from redis import Redis

        redis = Redis(connection_pool=RedisManager.get_pool())
        raw = redis.get(key)
        if not raw:
            return None, None
        data = json.loads(raw)  # type: ignore[arg-type]
        return data.get("id_token") or None, data.get("end_session_endpoint") or None
    except (RedisError, Exception):
        logger.exception("sso.failed_retrieve_oidc_id_token", user=user_id)
        return None, None


def delete_all_id_token_hints_for_user(user_id: int) -> int:
    """Delete all stored ``id_token_hint`` entries for a user."""
    try:
        from redis import Redis

        redis = Redis(connection_pool=RedisManager.get_pool())
        pattern = f"{_ID_TOKEN_PREFIX}{user_id}:*"
        keys = list(redis.scan_iter(match=pattern, count=100))
        if keys:
            return redis.delete(*keys)  # type: ignore[return-value]
        return 0
    except (RedisError, Exception):
        return 0
