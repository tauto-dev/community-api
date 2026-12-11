"""CORS configuration shared by root, tenant, and billing apps.

``CORS_ALLOW_ORIGINS=*`` combined with ``allow_credentials=True`` is not the
literal wildcard a `*` implies: Starlette detects the combination and echoes
back whatever ``Origin`` header the request sends instead, because browsers
reject a literal `*` on a credentialed response. That means any site can
issue a credentialed (cookie + Bearer) cross-origin request against the API
when this pair is active — fine for local dev, never for production. When
``CORS_ALLOW_CREDENTIALS=false``, `*` is the safe, literal wildcard: browsers
strip cookies/``Authorization`` from cross-origin responses regardless of
origin, so there is nothing to ride.
"""

import os

from shared.env import env_flag
from shared.observability.logging import get_logger

logger = get_logger(__name__)


def get_cors_config() -> dict:
    """Build kwargs for ``app.add_middleware(CORSMiddleware, **cfg)``.

    ``CORS_ALLOW_ORIGINS``: comma-separated origins, or ``*``. Falls back to
    ``FRONTEND_URL`` when unset — never defaults to ``*`` on its own, so a
    deployment that forgets to set it doesn't inherit the old wildcard
    behavior.
    """
    raw_origins = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
    if raw_origins == "*":
        origins = ["*"]
    elif raw_origins:
        origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
    else:
        frontend_url = os.getenv("FRONTEND_URL", "").strip()
        origins = [frontend_url] if frontend_url else []

    allow_credentials = env_flag("CORS_ALLOW_CREDENTIALS", default=True)

    if origins == ["*"] and allow_credentials:
        logger.warning(
            "cors.wildcard_with_credentials",
            detail="CORS_ALLOW_ORIGINS=* with CORS_ALLOW_CREDENTIALS=true echoes "
            "the request Origin back — any site can send credentialed requests. "
            "Dev-only; set CORS_ALLOW_ORIGINS to explicit origin(s) in production.",
        )

    return {
        "allow_origins": origins,
        "allow_credentials": allow_credentials,
        "allow_methods": ["*"],
        "allow_headers": ["*"],
    }
