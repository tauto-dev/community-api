"""Shared server-side session configuration for FastAPI.

For FastAPI, we use a JWT-based session approach combined with Redis
for storing OAuth state/nonce. This uses Starlette SessionMiddleware
for cross-site provider redirects.

This module uses the centralized Redis connection pool from redis_client.py
for better connection management and performance.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import timedelta

from redis import Redis
from redis.exceptions import RedisError

from shared.cache.client import RedisManager
from shared.env import env_flag, is_development
from shared.env import secret_key as env_secret_key
from shared.observability.logging import get_logger

logger = get_logger(__name__)


def _get_session_lifetime() -> timedelta:
    """Get session lifetime from environment or default."""
    hours = int(os.getenv("SESSION_LIFETIME_HOURS", "3"))
    return timedelta(hours=hours)


def _get_session_cookie_max_age() -> int:
    """Get session cookie max_age in seconds.

    This is deliberately independent from JWT_EXPIRATION_MINUTES.
    The session cookie is the long-lived outer container that allows
    sliding JWT refresh across multiple short-lived JWT cycles.
    Default: 24 hours (well above any reasonable JWT_EXPIRATION_MINUTES).
    """
    hours = int(os.getenv("SESSION_COOKIE_MAX_AGE_HOURS", "24"))
    return hours * 3600


def _get_session_id_length() -> int:
    """Get session ID length from environment or default."""
    return int(os.getenv("SESSION_ID_LENGTH", "32"))


class RedisSessionStore:
    """
    Redis-based session store for FastAPI.

    Provides methods to store and retrieve session data in Redis,
    useful for OAuth state/nonce storage during provider redirects.
    """

    PREFIX = "tauto:session:"

    def __init__(self) -> None:
        self._redis: Redis | None = None

    @property
    def redis(self) -> Redis:
        """Lazy initialization of Redis client."""
        if self._redis is None:
            self._redis = Redis(connection_pool=RedisManager.get_pool())
        return self._redis

    def create_session(self, data: dict, ttl_seconds: int | None = None) -> str:
        """
        Create a new session and return the session ID.

        Args:
            data: Session data to store
            ttl_seconds: Time to live in seconds (default: session lifetime from env)

        Returns:
            Session ID string
        """
        session_id = secrets.token_urlsafe(_get_session_id_length())
        key = f"{self.PREFIX}{session_id}"

        if ttl_seconds is None:
            ttl_seconds = int(_get_session_lifetime().total_seconds())

        try:
            self.redis.setex(key, ttl_seconds, json.dumps(data))
            return session_id
        except RedisError as e:
            logger.error("sessions.failed_create_session", error=e)
            raise

    def get_session(self, session_id: str) -> dict | None:
        """
        Retrieve session data by ID.

        Args:
            session_id: The session ID to look up

        Returns:
            Session data dict or None if not found
        """
        key = f"{self.PREFIX}{session_id}"
        try:
            data = self.redis.get(key)
            if data:
                return json.loads(data)  # type: ignore[arg-type]
            return None
        except RedisError as e:
            logger.error("sessions.failed_get_session", error=e)
            return None


# Global session store instance
session_store = RedisSessionStore()


def get_session_middleware_config(cookie_name: str = "session") -> dict:
    """
    Get configuration for Starlette's SessionMiddleware.

    Returns:
        Dict with session middleware configuration
    """
    secret_key = env_secret_key()
    # Secure unless this is explicitly development (plain http://localhost).
    cookie_secure = env_flag("SESSION_COOKIE_SECURE", default=not is_development())

    return {
        "secret_key": secret_key,
        "session_cookie": cookie_name,
        "max_age": _get_session_cookie_max_age(),
        "same_site": "lax",
        "https_only": cookie_secure,
    }


def check_session_health() -> bool:
    """
    Check if the session backend (Redis) is healthy.

    Returns:
        True if Redis is accessible, False otherwise
    """
    try:
        return RedisManager.health_check()
    except RedisError as e:
        logger.error("sessions.session_health_check_failed", error=e)
        return False
