"""
Redis-based caching utilities.

:class:`RedisCache` is the JSON-over-Redis primitive; :class:`NamespaceCache`
is its one consumer, caching each user's namespace list and invalidated by
every route that changes a membership.

Shared across replicas by construction — the cache lives in Redis, so an
invalidation on one replica is seen by all of them.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from typing import Any

from redis.exceptions import RedisError

from shared.cache.client import get_redis
from shared.observability.logging import get_logger

logger = get_logger(__name__)


# Default cache configuration
DEFAULT_TTL = int(os.getenv("CACHE_DEFAULT_TTL", "300"))  # 5 minutes
CACHE_PREFIX = "tauto:cache:"


class CacheKeyBuilder:
    """Build consistent cache keys from various inputs."""

    @staticmethod
    def from_parts(*parts: str) -> str:
        """Generate a cache key from string parts."""
        return f"{CACHE_PREFIX}{':'.join(str(p) for p in parts)}"


class RedisCache:
    """
    Redis-based cache with JSON serialization.

    Usage:
        cache = RedisCache()

        # Set a value
        cache.set('user:123', {'name': 'John'}, ttl=300)

        # Get a value
        user = cache.get('user:123')

        # Delete a value
        cache.delete('user:123')

        # Delete by pattern
        cache.delete_pattern('user:*')
    """

    def __init__(self):
        # Any: redis-py types sync replies as `Awaitable | value`; this client is sync.
        self._redis: Any = get_redis()

    def _serialize(self, value: Any) -> str:
        """Serialize a value to JSON string."""
        return json.dumps(value, default=str)

    def _deserialize(self, data: bytes | None) -> Any:
        """Deserialize JSON string to Python object."""
        if data is None:
            return None
        try:
            return json.loads(data.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            logger.warning("decorators.cache_deserialization_failed", error=e)
            return None

    def get(self, key: str) -> Any:
        """Get a cached value by key."""
        full_key = key if key.startswith(CACHE_PREFIX) else f"{CACHE_PREFIX}{key}"
        try:
            data = self._redis.get(full_key)
            return self._deserialize(data)
        except RedisError as e:
            logger.error("decorators.cache_get_failed", error=e)
            return None

    def set(
        self,
        key: str,
        value: Any,
        ttl: int | timedelta = DEFAULT_TTL,
    ) -> bool:
        """
        Set a cached value with optional TTL.

        Args:
            key: Cache key
            value: Value to cache (will be JSON serialized)
            ttl: Time-to-live in seconds or timedelta

        Returns:
            True if successful, False otherwise
        """
        full_key = key if key.startswith(CACHE_PREFIX) else f"{CACHE_PREFIX}{key}"

        if isinstance(ttl, timedelta):
            ttl = int(ttl.total_seconds())

        try:
            serialized = self._serialize(value)
            return bool(self._redis.setex(full_key, ttl, serialized))
        except RedisError as e:
            logger.error("decorators.cache_set_failed", error=e)
            return False

    def delete(self, key: str) -> bool:
        """Delete a cached value."""
        full_key = key if key.startswith(CACHE_PREFIX) else f"{CACHE_PREFIX}{key}"
        try:
            return bool(self._redis.delete(full_key))
        except RedisError as e:
            logger.error("decorators.cache_delete_failed", error=e)
            return False

    def delete_pattern(self, pattern: str) -> int:
        """
        Delete all keys matching a pattern.

        Warning: Use sparingly in production as SCAN can be slow.

        Args:
            pattern: Redis key pattern (e.g., 'user:*')

        Returns:
            Number of keys deleted
        """
        full_pattern = pattern if pattern.startswith(CACHE_PREFIX) else f"{CACHE_PREFIX}{pattern}"
        deleted = 0

        try:
            cursor = 0
            while True:
                cursor, keys = self._redis.scan(cursor, match=full_pattern, count=100)
                if keys:
                    deleted += self._redis.delete(*keys)
                if cursor == 0:
                    break
            return deleted
        except RedisError as e:
            logger.error("decorators.cache_delete_pattern_failed", error=e)
            return deleted

    def exists(self, key: str) -> bool:
        """Check if a key exists in cache."""
        full_key = key if key.startswith(CACHE_PREFIX) else f"{CACHE_PREFIX}{key}"
        try:
            return bool(self._redis.exists(full_key))
        except RedisError as e:
            logger.error("decorators.cache_exists_check_failed", error=e)
            return False

    def ttl(self, key: str) -> int:
        """Get remaining TTL for a key in seconds. Returns -1 if no TTL, -2 if not exists."""
        full_key = key if key.startswith(CACHE_PREFIX) else f"{CACHE_PREFIX}{key}"
        try:
            return self._redis.ttl(full_key)
        except RedisError as e:
            logger.error("decorators.cache_ttl_check_failed", error=e)
            return -2


# Pre-configured cache instances for specific use cases
class NamespaceCache:
    """Cache utilities for namespace data."""

    PREFIX = "namespace"
    DEFAULT_TTL = 300  # 5 minutes

    @classmethod
    def key(cls, namespace: str) -> str:
        return CacheKeyBuilder.from_parts(cls.PREFIX, namespace)

    @classmethod
    def user_namespaces_key(cls, user_id: int) -> str:
        return CacheKeyBuilder.from_parts(cls.PREFIX, "user", str(user_id))

    @classmethod
    def get(cls, namespace: str) -> dict | None:
        return RedisCache().get(cls.key(namespace))

    @classmethod
    def set(cls, namespace: str, data: dict, ttl: int | None = None) -> bool:
        return RedisCache().set(cls.key(namespace), data, ttl or cls.DEFAULT_TTL)

    @classmethod
    def get_user_namespaces(cls, user_id: int) -> list | None:
        return RedisCache().get(cls.user_namespaces_key(user_id))

    @classmethod
    def set_user_namespaces(cls, user_id: int, namespaces: list, ttl: int | None = None) -> bool:
        return RedisCache().set(
            cls.user_namespaces_key(user_id),
            namespaces,
            ttl or cls.DEFAULT_TTL,
        )

    @classmethod
    def invalidate_user(cls, user_id: int) -> bool:
        return RedisCache().delete(cls.user_namespaces_key(user_id))
