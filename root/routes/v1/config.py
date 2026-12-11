"""
Server-side configuration endpoint.

Exposes safe, non-sensitive server-side configuration values so the frontend
can stay in sync with the API without duplicating env vars.

Not public: reachable only by trusted peers presenting the internal shared
secret (the Next.js server / Edge middleware). Browsers never call it directly.
"""

import os

from fastapi import APIRouter

from root.dependencies import RootDB
from shared.env import community_namespace, edition, is_community
from shared.models.Namespace import Namespace
from shared.models.User import User
from shared.security.auth import InternalAuth
from shared.web.schemas import ResponseModel

router = APIRouter(tags=["config"])


class ValidationConstraints(ResponseModel):
    password_min_length: int
    password_max_length: int
    name_min_length: int
    name_max_length: int
    email_max_length: int


class PublicConfig(ResponseModel):
    jwt_expiration_minutes: int
    token_refresh_buffer_minutes: int
    billing_enabled: bool
    edition: str
    registration_open: bool
    validation: ValidationConstraints
    # Community only (single built-in namespace): its public branding, shown on
    # the login page. Cloud: never exposed.
    instance_name: str | None = None
    has_logo: bool = False
    logo_version: str | None = None


@router.get("/api/v1/config", response_model=PublicConfig)
def get_config(_: InternalAuth, db: RootDB) -> PublicConfig:
    """Return non-sensitive server-side configuration values.

    Requires the internal shared secret (``X-Internal-Secret``) — this is a
    service-to-service endpoint for the frontend server, not a public route.
    """
    ns = (
        db.query(Namespace).filter_by(name=community_namespace()).first()
        if is_community()
        else None
    )
    return PublicConfig(
        instance_name=(ns.display_name or ns.name) if ns else None,
        has_logo=bool(ns and ns.logo_etag),
        logo_version=ns.logo_etag if ns else None,
        jwt_expiration_minutes=int(os.getenv("JWT_EXPIRATION_MINUTES", "180")),
        token_refresh_buffer_minutes=int(os.getenv("TOKEN_REFRESH_BUFFER_MINUTES", "5")),
        billing_enabled=os.getenv("BILLING_ENABLED", "false").lower() in ("true", "1", "yes"),
        edition=edition(),
        # Cloud: open sign-up. Community: only the first account registers freely.
        registration_open=not is_community() or db.query(User.id).first() is None,
        validation=ValidationConstraints(
            password_min_length=int(os.getenv("PASSWORD_MIN_LENGTH", "8")),
            password_max_length=int(os.getenv("PASSWORD_MAX_LENGTH", "128")),
            name_min_length=2,
            name_max_length=64,
            email_max_length=128,
        ),
    )
