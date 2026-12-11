"""
Centralized authentication utilities.
Shared between root and tenant APIs.
FastAPI-compatible with dependency injection.
"""

import asyncio
import hmac
import os
from functools import wraps
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import Session, joinedload

from shared.database import ROOT_DB_NAME
from shared.env import is_development
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.jwt import decode_token
from shared.settings import CoreSettings, TokenRole

logger = get_logger(__name__)


class AuthConfig:
    """Configuration holder for auth settings."""

    secret_key: str = ""
    internal_shared_secret: str = ""


# Global config instance (initialized by app startup)
auth_config = AuthConfig()

# ── FastAPI security scheme declarations ─────────────────────────
# These generate the OpenAPI security schema (Authorize button in Swagger UI).
# They are used as token extractors only — actual validation happens below.
_bearer_scheme = HTTPBearer(auto_error=False)
_api_key_header = APIKeyHeader(name="X-API-Token", auto_error=False)


def configure_auth(
    secret_key: str,
    internal_shared_secret: str = "",
    *,
    tokens: TokenRole = "verify",
    fernet: bool = True,
) -> None:
    """Configure authentication settings. Call during app startup.

    *tokens* is this app's part in user tokens: the root API signs them
    (``JWT_PRIVATE_KEY``), the tenant and billing APIs only verify them
    (``JWT_PUBLIC_KEY``), and the admin API uses neither.
    """
    if not is_development():
        # The values given here win over the environment; the rest (JWT keys,
        # Fernet key) is read from it.
        problems = CoreSettings(
            secret_key=secret_key, internal_shared_secret=internal_shared_secret
        ).problems(tokens, fernet=fernet)
        if problems:
            logger.critical("auth.unsafe_config_outside_development", problems=problems)
            os._exit(1)
    auth_config.secret_key = secret_key
    auth_config.internal_shared_secret = internal_shared_secret


def decode_jwt_token(token: str) -> dict:
    """Decode and validate a JWT bearer token.

    Raises HTTPException 401 on any validation failure (expired, invalid, blacklisted).
    Returns the decoded payload dict on success.
    """
    try:
        data = decode_token(token, auth_config.secret_key)
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    # Partial tokens (scope="2fa", issued mid-login) are not session tokens.
    if "scope" in data:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check token blacklist (populated on logout)
    from shared.security.jwt import is_token_blacklisted

    if is_token_blacklisted(data.get("jti")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return data


def get_root_db_session():
    """Dependency to get root database session.

    Request-scoped, not thread-scoped: FastAPI runs this sync dependency in a
    worker thread while an ``async def`` handler runs on the event loop, so a
    thread-local session would be cleaned up on a different thread than the one
    that used it — leaking its connection and carrying its identity map into
    later requests.
    """
    from shared.database import DatabaseManager

    session = DatabaseManager.create_session(ROOT_DB_NAME)
    try:
        yield session
    finally:
        session.close()


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)] = None,
    db: Session = Depends(get_root_db_session),
) -> User:
    """
    FastAPI dependency that validates JWT token and returns User object.
    User is always loaded from ROOT database (control plane).
    Expects: Authorization: Bearer <jwt>

    Usage:
        @app.get("/users/me")
        def get_me(user: User = Depends(get_current_user)):
            return {"id": user.id, "name": user.name}
    """
    # Reject missing credentials or API tokens (tauto_ prefix)
    if (
        not credentials
        or not credentials.credentials
        or credentials.credentials.startswith("tauto_")
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token not found in request's header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return await asyncio.to_thread(_load_authenticated_user, credentials.credentials, db)


def _load_authenticated_user(token: str, db: Session) -> User:
    """Run the sync token + ORM lookup path off the event loop."""
    data = decode_jwt_token(token)
    try:
        user = db.get(User, data["id"], options=[joinedload(User.namespaces)])
    except SQLAlchemyTimeoutError:
        logger.warning(
            "db.pool_timeout",
            dependency="shared.security.auth.get_current_user",
            **_pool_snapshot(db),
        )
        raise

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )

    check_session_user(data, user)
    return user


def check_session_user(data: dict, user: User) -> None:
    """Reject tokens issued before the user's last password/email change, and
    every token of a disabled user.

    Session tokens always carry ``tv``; a missing claim must not match version 0.
    """
    from shared.security.activity import ensure_enabled

    token_version = data.get("tv")
    if token_version is None or token_version != getattr(user, "token_version", 0):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session invalidated — please log in again",
            headers={"WWW-Authenticate": "Bearer"},
        )
    ensure_enabled(user)


def _pool_snapshot(db: Session) -> dict[str, int]:
    """Best-effort pool stats for timeout observability."""
    try:
        bind = db.get_bind()
        pool = getattr(bind, "pool", None)
        if pool is None:
            return {}
        snapshot: dict[str, int] = {}
        for attr, label in (
            ("checkedout", "checked_out"),
            ("size", "pool_size"),
            ("overflow", "overflow"),
        ):
            getter = getattr(pool, attr, None)
            if callable(getter):
                snapshot[label] = int(getter())
        return snapshot
    except Exception:
        return {}


# Type alias for dependency injection
CurrentUser = Annotated[User, Depends(get_current_user)]


async def verify_internal_auth(
    x_internal_secret: Annotated[str | None, Header(alias="X-Internal-Secret")] = None,
) -> bool:
    """
    FastAPI dependency for internal API calls between services.
    Validates shared secret.

    Usage:
        @app.post("/internal/provision")
        def internal_provision(_: bool = Depends(verify_internal_auth)):
            ...
    """
    expected = auth_config.internal_shared_secret or ""
    if (
        not x_internal_secret
        or not expected
        or not hmac.compare_digest(x_internal_secret.encode(), expected.encode())
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized internal request",
        )
    return True


# Type alias for internal auth dependency
InternalAuth = Annotated[bool, Depends(verify_internal_auth)]


# Legacy decorator support for gradual migration
def token_required():
    """
    Legacy decorator that validates JWT token and injects User object.

    Note: For new FastAPI routes, prefer using Depends(get_current_user).
    This decorator is kept for backwards compatibility during migration.
    """

    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            # This will be called in a request context

            # Implementation for legacy support - routes should migrate to Depends()
            raise NotImplementedError(
                "token_required() decorator is deprecated. "
                "Use 'user: User = Depends(get_current_user)' instead."
            )

        return decorated_function

    return decorator


def internal_auth_required():
    """
    Legacy decorator for internal API calls between services.

    Note: For new FastAPI routes, prefer using Depends(verify_internal_auth).
    """

    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            raise NotImplementedError(
                "internal_auth_required() decorator is deprecated. "
                "Use 'Depends(verify_internal_auth)' instead."
            )

        return decorated_function

    return decorator
