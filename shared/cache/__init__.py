"""
Cache package — Redis client, caching helpers, and rate limiting.

Provides the shared Redis connection pool, the namespaced cache helpers, and
the sliding-window rate limiter used by both Root and Tenant APIs.
"""

from shared.cache.client import RedisManager, get_redis, redis_available
from shared.cache.decorators import (
    CacheKeyBuilder,
    NamespaceCache,
    RedisCache,
)
from shared.cache.rate_limit_core import RateLimiter, RateLimitExceeded, get_client_ip
from shared.cache.rate_limit_deps import create_rate_limit_dependency
from shared.cache.rate_limit_middleware import RateLimitMiddleware

__all__ = [
    # client
    "RedisManager",
    "get_redis",
    "redis_available",
    # caches
    "CacheKeyBuilder",
    "NamespaceCache",
    "RedisCache",
    # rate limiting
    "RateLimitExceeded",
    "RateLimiter",
    "RateLimitMiddleware",
    "create_rate_limit_dependency",
    "get_client_ip",
]
