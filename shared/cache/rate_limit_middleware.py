"""Application-wide rate limiting as ASGI middleware."""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse

from shared.cache import rate_limit_core
from shared.observability.logging import get_logger

logger = get_logger(__name__)


class RateLimitMiddleware:
    """
    Global rate limiting middleware for FastAPI.

    Usage:
        app.add_middleware(RateLimitMiddleware, limit=100, window=60)
    """

    def __init__(
        self,
        app,
        limit: int = rate_limit_core.DEFAULT_API_LIMIT,
        window: int = rate_limit_core.DEFAULT_API_WINDOW,
        exempt_paths: list[str] | None = None,
    ):
        self.app = app
        self.limit = limit
        self.window = window
        self.exempt_paths = exempt_paths or ["/health", "/ready", "/live"]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        request = Request(scope, receive)

        # Skip exempt paths
        if any(request.url.path.startswith(path) for path in self.exempt_paths):
            return await self.app(scope, receive, send)

        ip = rate_limit_core.get_client_ip(request)
        key = f"global:{ip}"

        try:
            limiter = rate_limit_core.RateLimiter()
            allowed, remaining, retry_after = limiter.check(key, self.limit, self.window)

            if not allowed:
                response = JSONResponse(
                    status_code=429,
                    content={
                        "error": "Too many requests. Please try again later.",
                        "retry_after": retry_after,
                    },
                    headers={
                        "Retry-After": str(retry_after),
                        "X-RateLimit-Limit": str(self.limit),
                        "X-RateLimit-Remaining": "0",
                    },
                )
                return await response(scope, receive, send)

        except Exception as e:
            logger.error("rate_limiter.rate_limit_middleware_error", error=e)
            # Fail open

        return await self.app(scope, receive, send)
