"""Whether a namespace enforces SSO, and whether a user has passed it recently."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import cast

from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from shared.cache.client import RedisManager
from shared.models.SSOConnection import SSOConnection
from shared.observability.logging import get_logger

logger = get_logger(__name__)


# ── SSO enforcement state ────────────────────────────────────────
# Lives here rather than in tenant/cloud/services/sso_service.py because the Billing
# API enforces SSO too and must not import the tenant package. Neither function
# needs anything tenant-specific: one queries a shared model, the other reads a
# Redis key.

SSO_VERIFIED_PREFIX = "tauto:sso_verified:"
SSO_VERIFIED_DEFAULT_TTL = 86400  # 24 h fallback when IdP omits expires_in

# Namespace-level key that persists the last known token lifetime for a
# connection.  Written on every successful callback alongside the user key so
# the workspace management page can display the value even when the current
# user's verification key has expired.  TTL is 30 days (purely advisory).
SSO_TOKEN_LIFETIME_PREFIX = "tauto:sso_token_lifetime:"
SSO_TOKEN_LIFETIME_TTL = 60 * 60 * 24 * 30  # 30 days


def is_sso_enforced(tenant_session: Session) -> bool:
    """Return True if any enabled SSO connection enforces SSO for this namespace."""
    return (
        tenant_session.query(SSOConnection).filter_by(enabled=True, enforce_sso=True).first()
        is not None
    )


def is_sso_verified(user_id: int, namespace: str) -> bool:
    """Check whether a user has completed SSO authentication for a namespace."""
    try:
        from redis import Redis

        redis = Redis(connection_pool=RedisManager.get_pool())
        key = f"{SSO_VERIFIED_PREFIX}{user_id}:{namespace}"
        return redis.exists(key) == 1
    except (RedisError, Exception):
        logger.exception("sso.failed_check_sso_verification", user=user_id, ns=namespace)
        # Fail closed: this check is the namespace's SSO boundary. Letting
        # everyone in while Redis is down would make the gate optional.
        return False


def mark_sso_verified(
    user_id: int, namespace: str, connection_id: int, expires_in: int | None = None
) -> bool:
    """Mark a user as SSO-verified for a namespace.

    Here, not in tenant/cloud/services/sso_service.py, because root's token refresh
    renews the pass too and the Root API image ships without the tenant package.

    Called after a successful SSO callback.  Uses ``expires_in`` from the
    IdP token response as the Redis TTL so the verification naturally aligns
    with the Keycloak access-token lifetime.  Falls back to
    ``SSO_VERIFIED_DEFAULT_TTL`` when the IdP does not provide the value.

    Also writes a namespace-level token-lifetime key so the workspace page can
    display the value even when the user's own verification key has expired.
    """
    try:
        from redis import Redis

        redis = Redis(connection_pool=RedisManager.get_pool())
        ttl = int(expires_in) if expires_in and expires_in > 0 else SSO_VERIFIED_DEFAULT_TTL

        # Per-user verification key
        user_key = f"{SSO_VERIFIED_PREFIX}{user_id}:{namespace}"
        data = json.dumps(
            {
                "connection_id": connection_id,
                "verified_at": datetime.now(UTC).isoformat(),
            }
        )
        redis.setex(user_key, ttl, data)

        # Namespace-level lifetime key (advisory, long-lived)
        lifetime_key = f"{SSO_TOKEN_LIFETIME_PREFIX}{namespace}:{connection_id}"
        redis.setex(lifetime_key, SSO_TOKEN_LIFETIME_TTL, str(ttl))

        logger.info(
            "sso_service.sso_verified_s", user=user_id, ns=namespace, conn=connection_id, ttl=ttl
        )
        return True
    except (RedisError, Exception):
        logger.exception("sso_service.failed_mark_sso_verified", user=user_id, ns=namespace)
        return False


# Which namespace SSO a user last passed: root's token refresh renews that IdP
# session and logout ends it. Kept in Redis because root and tenant no longer
# share a session cookie.
_SSO_LAST_PREFIX = "tauto:sso_last:"
_SSO_LAST_TTL = 30 * 24 * 3600


def remember_sso_login(user_id: int, namespace: str, connection_id: int) -> None:
    import json

    from redis import Redis

    Redis(connection_pool=RedisManager.get_pool()).setex(
        f"{_SSO_LAST_PREFIX}{user_id}",
        _SSO_LAST_TTL,
        json.dumps({"namespace": namespace, "connection_id": connection_id}),
    )


def last_sso_login(user_id: int) -> tuple[str, int] | None:
    import json

    from redis import Redis

    raw = Redis(connection_pool=RedisManager.get_pool()).get(f"{_SSO_LAST_PREFIX}{user_id}")
    if not raw:
        return None
    data = json.loads(cast(str, raw))
    return data["namespace"], int(data["connection_id"])


def forget_sso_login(user_id: int) -> None:
    from redis import Redis

    Redis(connection_pool=RedisManager.get_pool()).delete(f"{_SSO_LAST_PREFIX}{user_id}")
