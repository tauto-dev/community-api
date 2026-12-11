"""
Tenant-specific authentication and authorization utilities.
FastAPI implementation with dependency injection.

Supports two authentication methods:
1. JWT session tokens (via Authorization: Bearer <jwt> header) - for web UI
2. API tokens (via X-API-Token or Authorization: Bearer header) - for programmatic access
"""

from typing import Annotated

from fastapi import Depends, Header, HTTPException, Query, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, joinedload

from shared.database.session import get_db_session
from shared.models import User
from shared.models.APIToken import APIToken
from shared.models.NamespaceUser import NamespaceUser
from shared.observability.logging import get_logger
from shared.security.auth import get_current_user, get_root_db_session
from shared.security.namespace_rbac import (
    authorize_namespace,
    resolve_namespace_member,
)
from shared.security.namespace_rbac import (
    require_namespace_membership as _require_namespace_access,
)
from tenant.utils import auth_api_token, auth_permissions

logger = get_logger(__name__)


# FastAPI security scheme declarations — generate OpenAPI security schema
_bearer_scheme = HTTPBearer(auto_error=False)


_api_key_header = APIKeyHeader(name="X-API-Token", auto_error=False)


class NamespaceContext:
    """Context object containing namespace user and namespace name."""

    def __init__(self, user: NamespaceUser, namespace: str, api_token: APIToken | None = None):
        self.user = user
        self.namespace = namespace
        self.api_token = api_token  # Set if using API token auth
        # Built once per request by the auth dependency: the audit log's actor.
        from tenant.services.audit import set_actor

        name = getattr(user, "name", None)
        set_actor(f"{name} (API token)" if name and api_token is not None else name)

    @property
    def is_api_token_auth(self) -> bool:
        """Returns True if authenticated via API token."""
        return self.api_token is not None


# ── Shared auth building blocks ──────────────────────────────────
# These helpers are used by both the JWT and API-token authentication
# flows below so the namespace/SSO/permission logic lives in one place.


def _load_root_user(user_id: int) -> User | None:
    """Load a root ``User`` (with namespaces) from the root database."""
    user = None
    for db in get_root_db_session():
        user = db.get(User, user_id, options=[joinedload(User.namespaces)])
        break
    return user


def _sso_applies(request: Request) -> bool:
    """SSO is enforced for every route except the SSO admin panel itself, so an
    admin can always reach the screens that fix a broken SSO configuration."""
    return auth_permissions.resolve_blueprint_name(request.url.path.strip("/")) != "sso"


async def get_namespace_context(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)] = None,
    x_api_token: Annotated[str | None, Depends(_api_key_header)] = None,
    x_namespace: Annotated[str | None, Header(alias="X-Namespace")] = None,
    namespace: str | None = Query(None),
) -> NamespaceContext:
    """
    FastAPI dependency that validates authentication and returns NamespaceContext.

    Supports two authentication methods:
    1. API Token (X-API-Token or Authorization: Bearer tauto_xxx) - for programmatic access
    2. JWT session token (Authorization: Bearer <jwt>) - for web UI

    API Token authentication takes precedence: if the Authorization header value
    starts with 'Bearer tauto_' it is treated as an API token; otherwise the
    full header value is treated as a JWT bearer token.

    Usage:
        @router.get("/items")
        async def get_items(ctx: NamespaceAuth):
            # ctx.user is the NamespaceUser
            # ctx.namespace is the namespace name
            # ctx.is_api_token_auth indicates auth method
            ...
    """
    # Determine auth method: API token takes precedence.
    # API token may come from X-API-Token header or as a tauto_-prefixed Bearer.
    raw_bearer = credentials.credentials if credentials else None
    api_token_value: str | None = None
    if x_api_token:
        api_token_value = x_api_token
    elif raw_bearer and raw_bearer.startswith("tauto_"):
        api_token_value = raw_bearer

    if api_token_value:
        return await auth_api_token.get_namespace_context_api_token(
            request, api_token_value, x_namespace
        )

    # JWT path — reject if no Bearer credential at all
    if not raw_bearer:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Provide X-API-Token header or Authorization: Bearer <token> header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Decode JWT using shared helper (raises HTTPException on failure)
    if not namespace:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="namespace is required",
        )

    from shared.security.auth import check_session_user, decode_jwt_token

    data = decode_jwt_token(raw_bearer)

    user = _load_root_user(data["id"])
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    check_session_user(data, user)

    required_permission = auth_permissions._JWT_PERMISSION_MAP.get(request.method)
    if required_permission is None:
        raise HTTPException(
            status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
            detail="Unsupported method",
        )

    # Membership → SSO → roles → flag, all in the shared chain the Billing API
    # uses too. Only the resource resolution is tenant-specific: it comes from
    # the request path, where billing states its resource explicitly.
    nsp_user = authorize_namespace(
        user,
        namespace,
        auth_permissions.resolve_permission_blueprints(request.url.path),
        required_permission,
        enforce_sso=_sso_applies(request),
    )
    return NamespaceContext(user=nsp_user, namespace=namespace)


async def get_namespace_member_context_jwt(
    request: Request,
    user: User = Depends(get_current_user),
    namespace: str | None = Query(None),
) -> NamespaceContext:
    """
    Lightweight namespace membership check — no specific permission required.
    Validates that the caller is authenticated and belongs to the namespace.
    Intended for self-service endpoints (e.g. GET /users/me).
    """
    _require_namespace_access(user, namespace)
    assert namespace is not None  # _require_namespace_access raises if None

    # SSO enforcement and the role load share one existence check and one tenant
    # session — see resolve_namespace_member. `_sso_applies` keeps the SSO admin
    # routes reachable so an admin can never lock themselves out of the screens
    # that fix a broken SSO configuration.
    nsp_user = resolve_namespace_member(user, namespace, enforce_sso=_sso_applies(request))
    if not nsp_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User not found in namespace",
        )

    return NamespaceContext(user=nsp_user, namespace=namespace)


# Type alias for cleaner dependency injection
NamespaceAuth = Annotated[NamespaceContext, Depends(get_namespace_context)]


NamespaceMemberAuth = Annotated[NamespaceContext, Depends(get_namespace_member_context_jwt)]


def get_tenant_db(ctx: NamespaceContext = Depends(get_namespace_context)):
    """
    Dependency to get tenant database session.
    Must be used after namespace authentication.
    """
    yield from get_db_session(ctx.namespace)


TenantDB = Annotated[Session, Depends(get_tenant_db)]
