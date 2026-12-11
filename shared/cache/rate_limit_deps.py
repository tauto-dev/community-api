"""Rate limits as FastAPI dependencies, per scope (login, register, api)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from redis.exceptions import RedisError

from shared.cache import rate_limit_core
from shared.observability.logging import get_logger

logger = get_logger(__name__)


def create_rate_limit_dependency(
    limit: int | None = None,
    window: int | None = None,
    scope: str = "api",
    key_prefix: str | None = None,
):
    """
    Create a FastAPI dependency for rate limiting.

    Args:
        limit: Maximum requests (default: based on scope)
        window: Time window in seconds (default: based on scope)
        scope: 'login', 'register', or 'api' for default limits
        key_prefix: Custom prefix for rate limit key

    Usage:
        rate_limit_login = create_rate_limit_dependency(scope="login")

        @app.post("/login")
        async def login(
            request: Request,
            _: bool = Depends(rate_limit_login)
        ):
            ...
    """
    # Set defaults based on scope
    if scope == "login":
        _limit = limit or rate_limit_core.DEFAULT_LOGIN_LIMIT
        _window = window or rate_limit_core.DEFAULT_LOGIN_WINDOW
    elif scope == "register":
        _limit = limit or rate_limit_core.DEFAULT_REGISTER_LIMIT
        _window = window or rate_limit_core.DEFAULT_REGISTER_WINDOW
    else:
        _limit = limit or rate_limit_core.DEFAULT_API_LIMIT
        _window = window or rate_limit_core.DEFAULT_API_WINDOW

    async def rate_limit_check(request: Request) -> bool:
        """Rate limit dependency."""
        ip = rate_limit_core.get_client_ip(request)
        endpoint = request.url.path
        prefix = key_prefix or scope
        key = f"{prefix}:{endpoint}:{ip}"

        try:
            allowed, remaining, retry_after = await asyncio.to_thread(
                _check_limit_sync, key, _limit, _window
            )

            # Store rate limit info for response headers
            request.state.rate_limit_remaining = remaining
            request.state.rate_limit_limit = _limit
            request.state.rate_limit_reset = int(time.time()) + _window

            if not allowed:
                logger.warning(
                    "rate_limiter.rate_limit_exceeded", key=key, ip=ip, endpoint=endpoint
                )
                raise rate_limit_core.RateLimitExceeded(
                    retry_after=retry_after,
                    limit=_limit,
                    reset_time=request.state.rate_limit_reset,
                )

        except rate_limit_core.RateLimitExceeded:
            raise
        except Exception as e:
            # Fail closed: these dependencies guard sign-in, OTP, 2FA and
            # account changes, where the limit is what stops guessing. The
            # global middleware is the one that stays open on an outage.
            logger.error("rate_limiter.rate_limiter_error", error=e)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Temporarily unavailable, please retry shortly",
            ) from e

        return True

    return rate_limit_check


def _check_limit_sync(key: str, limit: int, window: int) -> tuple[bool, int, int]:
    limiter = rate_limit_core.RateLimiter()
    return limiter.check(key, limit, window)


def enforce_limit(key: str, limit: int, window: int, *, fail_closed: bool = False) -> None:
    """Raise 429 once *key* has had *limit* calls in *window* seconds.

    A Redis outage lets the call through, unless *fail_closed*: then 503. Fail
    closed where the limit is what stops guessing (sign-in steps); open where
    it only caps floods.
    """
    try:
        allowed, _, retry_after = rate_limit_core.RateLimiter().check(key, limit, window)
    except (RedisError, OSError) as exc:  # OSError: a socket failure below redis-py
        logger.error("rate_limiter.unavailable", key=key, fail_closed=fail_closed)
        if fail_closed:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Temporarily unavailable, please retry shortly",
            ) from exc
        return
    if not allowed:
        logger.warning("rate_limiter.limit_exceeded", key=key)
        raise rate_limit_core.RateLimitExceeded(
            retry_after=retry_after, limit=limit, reset_time=int(time.time()) + retry_after
        )


def by_client_ip(request: Request) -> str:
    """For callers that reach the API directly: an IdP (SCIM), a browser (SSO start)."""
    return rate_limit_core.get_client_ip(request)


def by_namespace(request: Request) -> str:
    """For routes the front proxies, where every user shares the front server's IP."""
    return request.path_params.get("namespace") or request.query_params.get("namespace", "")


def create_abuse_limit(
    scope: str, limit: int, window: int = 60, key: Callable[[Request], str] = by_client_ip
):
    """A cap against floods, not a guard against guessing: fails open on a Redis
    outage, unlike ``create_rate_limit_dependency``."""

    def check(request: Request) -> None:
        enforce_limit(f"{scope}:{key(request)}", limit, window)

    return check


# Pre-configured dependencies for common use cases
rate_limit_login = create_rate_limit_dependency(scope="login")


rate_limit_register = create_rate_limit_dependency(scope="register")


rate_limit_api = create_rate_limit_dependency(scope="api")


# Type aliases for cleaner dependency injection
RateLimitLogin = Annotated[bool, Depends(rate_limit_login)]


RateLimitRegister = Annotated[bool, Depends(rate_limit_register)]


RateLimitAPI = Annotated[bool, Depends(rate_limit_api)]


# Generic rate limit dependency (alias for RateLimitAPI)
RateLimitDep = RateLimitAPI
