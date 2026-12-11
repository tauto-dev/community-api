"""
Rate limiting utilities using Redis for FastAPI.

Provides protection against brute force attacks on authentication endpoints
and API abuse prevention with sliding window rate limiting.
"""

from __future__ import annotations

import os
import time
from typing import Any

from fastapi import HTTPException, status
from redis.exceptions import RedisError

from shared.cache.client import get_redis
from shared.observability.logging import get_logger
from shared.web.http import get_client_ip  # noqa: F401 — re-exported for limiter callers

logger = get_logger(__name__)


# Default rate limit configurations
DEFAULT_LOGIN_LIMIT = int(os.getenv("RATE_LIMIT_LOGIN", "5"))


DEFAULT_LOGIN_WINDOW = int(os.getenv("RATE_LIMIT_LOGIN_WINDOW", "300"))  # 5 minutes


DEFAULT_REGISTER_LIMIT = int(os.getenv("RATE_LIMIT_REGISTER", "3"))


DEFAULT_REGISTER_WINDOW = int(os.getenv("RATE_LIMIT_REGISTER_WINDOW", "3600"))  # 1 hour


DEFAULT_API_LIMIT = int(os.getenv("RATE_LIMIT_API", "100"))


DEFAULT_API_WINDOW = int(os.getenv("RATE_LIMIT_API_WINDOW", "60"))  # 1 minute


# Lua script for atomic rate limiting with sliding window
# Returns: [allowed (0 or 1), remaining requests, retry_after seconds]
RATE_LIMIT_SCRIPT = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local window_start = now - window

-- Remove old entries outside the sliding window
redis.call('ZREMRANGEBYSCORE', key, '-inf', window_start)

-- Count current requests in window
local current = redis.call('ZCARD', key)

if current >= limit then
    -- Rate limited: find when oldest entry expires
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_after = 0
    if #oldest > 0 then
        retry_after = math.ceil((tonumber(oldest[2]) + window) - now)
    end
    return {0, 0, retry_after}
end

-- Add current request
redis.call('ZADD', key, now, now .. ':' .. math.random())

-- Set expiration on the key
redis.call('EXPIRE', key, window)

local remaining = limit - current - 1
return {1, remaining, 0}
"""


class RateLimiter:
    """
    Redis-based rate limiter using sliding window algorithm.

    Usage:
        limiter = RateLimiter()
        allowed, remaining, retry_after = limiter.check('login:192.168.1.1', limit=5, window=300)
        if not allowed:
            return f'Too many requests. Retry after {retry_after} seconds'
    """

    _script_sha: str | None = None

    def __init__(self):
        # Any: redis-py types sync replies as `Awaitable | value`; this client is sync.
        self._redis: Any = get_redis()
        self._ensure_script_loaded()

    def _ensure_script_loaded(self) -> None:
        """Load the Lua script if not already loaded."""
        if RateLimiter._script_sha is None:
            try:
                RateLimiter._script_sha = self._redis.script_load(RATE_LIMIT_SCRIPT)
            except RedisError as e:
                logger.error("rate_limiter.failed_load_rate_limit_script", error=e)
                RateLimiter._script_sha = None

    def check(
        self,
        key: str,
        limit: int,
        window: int,
    ) -> tuple[bool, int, int]:
        """
        Check if a request is allowed under the rate limit.

        Args:
            key: Unique identifier (e.g., 'login:192.168.1.1')
            limit: Maximum requests allowed in window
            window: Time window in seconds

        Returns:
            Tuple of (allowed, remaining_requests, retry_after_seconds)
        """
        now = int(time.time())
        full_key = f"tauto:ratelimit:{key}"

        try:
            if RateLimiter._script_sha:
                result = self._redis.evalsha(
                    RateLimiter._script_sha,
                    1,
                    full_key,
                    limit,
                    window,
                    now,
                )
            else:
                result = self._redis.eval(
                    RATE_LIMIT_SCRIPT,
                    1,
                    full_key,
                    limit,
                    window,
                    now,
                )

            allowed = bool(result[0])
            remaining = int(result[1])
            retry_after = int(result[2])

            return allowed, remaining, retry_after

        except RedisError as e:
            # Raised, never swallowed: whether an outage lets requests through
            # is the caller's call — the global middleware fails open, sign-in
            # limits fail closed (rate_limit_deps, admin throttle, 2FA).
            logger.error("rate_limiter.rate_limit_check_failed", error=e)
            raise


class RateLimitExceeded(HTTPException):
    """Exception raised when rate limit is exceeded."""

    def __init__(self, retry_after: int, limit: int, reset_time: int):
        super().__init__(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "error": "Too many requests. Please try again later.",
                "retry_after": retry_after,
            },
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(reset_time),
            },
        )
