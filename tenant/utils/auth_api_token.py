"""Namespace context for requests authenticated with an API token."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import Header, HTTPException, Request, status
from sqlalchemy.orm import joinedload

from shared.models.APIToken import APIToken
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.activity import ensure_enabled
from shared.security.auth import get_root_db_session
from shared.security.namespace_rbac import authorize_namespace
from shared.security.tokens import hash_token
from tenant.utils import auth_context, auth_permissions

logger = get_logger(__name__)


async def get_namespace_context_api_token(
    request: Request,
    token_value: str,
    x_namespace: Annotated[str | None, Header(alias="X-Namespace")] = None,
) -> auth_context.NamespaceContext:
    """
    API token-based authentication for programmatic access.
    Validates API token and checks permissions.
    """
    if not x_namespace:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-Namespace header required for API token authentication",
        )

    # Validate token format
    if not token_value.startswith("tauto_"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API token format",
            headers={"WWW-Authenticate": "Bearer"},
        )

    api_token = load_active_api_token(token_value)
    root_user = api_token.user
    assert root_user is not None  # set when api_token is found
    ensure_enabled(root_user)

    if api_token.namespace.name != x_namespace:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API token not authorized for this namespace",
        )
    resources = auth_permissions.resolve_permission_blueprints(request.url.path)
    if api_token.oauth_client_id is not None:
        _check_mcp_permission(request, api_token, x_namespace, resources)
    else:
        auth_permissions._check_api_token_permission(request, api_token)

    # Effective permission = token permissions ∩ the user's *current* role here:
    # roles can change after the token was issued (no hosts read any more → 403,
    # whatever the token says). SSO stays off for tokens: it is session-based.
    nsp_user = _authorize_role(root_user, x_namespace, resources, request.method)

    # Update last_used_at in a separate transaction
    for db in get_root_db_session():
        db.query(APIToken).filter(APIToken.id == api_token.id).update(
            {"last_used_at": datetime.now(UTC)}
        )
        db.commit()
        break

    return auth_context.NamespaceContext(user=nsp_user, namespace=x_namespace, api_token=api_token)


def _action(method: str) -> str:
    action = auth_permissions._API_TOKEN_PERMISSION_MAP.get(method)
    if action is None:
        raise HTTPException(
            status_code=status.HTTP_405_METHOD_NOT_ALLOWED, detail="Unsupported method"
        )
    return action


def _check_mcp_permission(
    request: Request, api_token: APIToken, namespace: str, resources: list[str]
) -> None:
    """Same check as for any token, worded for an assistant to relay to the user."""
    action = _action(request.method)
    if not any(api_token.has_permission(resource, action) for resource in resources):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"This connection doesn't allow {action} on {', '.join(resources)} "
                f"in {namespace}. The user can change this in Tauto → Account → "
                "API Tokens → Edit access."
            ),
        )


def _authorize_role(user: User, namespace: str, resources: list[str], method: str):
    """Shared membership → role chain, with a denial that names the cause."""
    try:
        return authorize_namespace(
            user,
            namespace,
            resources,
            auth_permissions._JWT_PERMISSION_MAP.get(method, "r"),
            enforce_sso=False,
        )
    except HTTPException as exc:
        if exc.status_code != status.HTTP_403_FORBIDDEN:
            raise
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Your role in {namespace} doesn't allow {_action(method)} on "
                f"{', '.join(resources)}."
            ),
        ) from exc


def load_active_api_token(token_value: str) -> APIToken:
    """Look up an API token by value; 401 unless it exists, is active and unexpired.

    Eager-loads ``namespace`` and ``user`` (with ``namespaces``, read by the
    membership check after the session closes). Shared with the MCP token
    verifier (``tenant/mcp_server/server.py``).
    """
    # Hash token and look up in root database
    token_hash = hash_token(token_value)

    api_token = None
    for db in get_root_db_session():
        api_token = (
            db.query(APIToken)
            .options(
                joinedload(APIToken.namespace),
                joinedload(APIToken.user).joinedload(User.namespaces),
            )
            .filter(APIToken.token_hash == token_hash)
            .first()
        )
        break

    if not api_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check if token is active
    if not api_token.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API token has been revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check if token has expired
    if api_token.expires_at and api_token.expires_at.replace(tzinfo=UTC) < datetime.now(UTC):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return api_token
