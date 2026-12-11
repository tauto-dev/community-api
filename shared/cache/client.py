"""
Centralized Redis client management with connection pooling.

Provides a singleton Redis client with:
- Connection pooling for better performance
- Health checks and retry logic
- Graceful error handling
- Thread-safe operations
"""

from __future__ import annotations

import os
from functools import wraps
from typing import Any
from urllib.parse import urlsplit

from redis import ConnectionPool, Redis
from redis.backoff import ExponentialBackoff
from redis.exceptions import (
    BusyLoadingError,
    ConnectionError,
    RedisError,
    TimeoutError,
)
from redis.retry import Retry

from shared.observability.logging import get_logger

logger = get_logger(__name__)


def _in_docker() -> bool:
    """Check if running inside Docker container."""
    return os.path.exists("/.dockerenv")


def _get_redis_url() -> str:
    """Get Redis URL from environment or use sensible defaults."""
    url = (os.getenv("REDIS_URL") or "").strip()
    if url:
        return url

    # Sensible defaults for local dev
    if _in_docker():
        return "redis://redis:6379/0"
    return "redis://127.0.0.1:6379/0"


def get_redis_url() -> str:
    """Return the configured Redis URL for clients with dedicated pools."""
    return _get_redis_url()


def _get_redis_config() -> dict:
    """Get Redis configuration from environment variables."""
    return {
        "max_connections": int(os.getenv("REDIS_MAX_CONNECTIONS", "50")),
        "socket_timeout": float(os.getenv("REDIS_SOCKET_TIMEOUT", "5.0")),
        "socket_connect_timeout": float(os.getenv("REDIS_CONNECT_TIMEOUT", "5.0")),
        "health_check_interval": int(os.getenv("REDIS_HEALTH_CHECK_INTERVAL", "30")),
        "retry_attempts": int(os.getenv("REDIS_RETRY_ATTEMPTS", "3")),
    }


def get_redis_config() -> dict:
    """Return shared Redis socket, retry, and pool settings."""
    return _get_redis_config()


class RedisManager:
    """
    Singleton Redis connection manager with connection pooling.

    Usage:
        redis = RedisManager.get_client()
        redis.set('key', 'value')
        value = redis.get('key')
    """

    _instance: RedisManager | None = None
    _pool: ConnectionPool | None = None
    _client: Redis | None = None

    def __new__(cls) -> RedisManager:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialize()
        return cls._instance

    def _initialize(self) -> None:
        """Initialize the Redis connection pool and client."""
        config = _get_redis_config()

        # Create retry strategy with exponential backoff
        retry = Retry(
            ExponentialBackoff(cap=10, base=0.5),
            config["retry_attempts"],
        )

        # Create connection pool
        self._pool = ConnectionPool.from_url(
            _get_redis_url(),
            max_connections=config["max_connections"],
            socket_timeout=config["socket_timeout"],
            socket_connect_timeout=config["socket_connect_timeout"],
            socket_keepalive=True,
            health_check_interval=config["health_check_interval"],
            retry=retry,
            retry_on_error=[ConnectionError, TimeoutError, BusyLoadingError],
            decode_responses=False,  # Sessions need bytes
        )

        # Create client with connection pool
        self._client = Redis(connection_pool=self._pool)

        # Host/port/db only: the URL may carry a password.
        url = urlsplit(_get_redis_url())
        logger.info(
            "client.redis_connection_pool_initialized",
            redis_host=url.hostname,
            redis_port=url.port,
            redis_db=url.path.lstrip("/"),
        )

    @classmethod
    def get_client(cls) -> Redis:
        """Get the Redis client instance."""
        instance = cls()
        if instance._client is None:
            raise RuntimeError("Redis client not initialized")
        return instance._client

    @classmethod
    def get_pool(cls) -> ConnectionPool:
        """Get the connection pool for session storage."""
        instance = cls()
        if instance._pool is None:
            raise RuntimeError("Redis pool not initialized")
        return instance._pool

    @classmethod
    def health_check(cls) -> bool:
        """Check if Redis is healthy and responsive."""
        try:
            client = cls.get_client()
            return client.ping()  # type: ignore[return-value]
        except RedisError as e:
            logger.error("client.redis_health_check_failed", error=e)
            return False

    @classmethod
    def close(cls) -> None:
        """Close all Redis connections and reset the singleton."""
        if cls._instance is not None:
            if cls._instance._pool is not None:
                cls._instance._pool.disconnect()
            cls._instance._client = None
            cls._instance._pool = None
            cls._instance = None
            logger.info("Redis connections closed")


def get_redis() -> Redis:
    """
    Convenience function to get the Redis client.

    Usage:
        from shared.cache.client import get_redis

        redis = get_redis()
        redis.set('key', 'value')
    """
    return RedisManager.get_client()


def redis_available(fallback: Any = None):
    """
    Decorator that gracefully handles Redis unavailability.

    If Redis is unavailable, returns the fallback value instead of raising.

    Usage:
        @redis_available(fallback=None)
        def get_cached_data(key):
            return redis.get(key)
    """

    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except RedisError as e:
                logger.warning("client.redis_operation_failed_using_fallback", error=e)
                return fallback

        return wrapper

    return decorator
