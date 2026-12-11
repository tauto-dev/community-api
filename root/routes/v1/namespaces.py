"""Namespace listing and root-admin settings routes, plus the access checks the
other namespace route modules share."""

from fastapi import APIRouter, HTTPException, Request, Response, UploadFile, status
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from root.dependencies import RootDB
from root.schemas.namespaces import (
    NamespaceSettingsResponse,
    NamespaceSettingsUpdate,
    UserNamespacesResponse,
)
from root.services import audit_events
from root.services.namespace_branding import (
    LOGO_MAX_BYTES,
    BrandingError,
    clean_display_name,
    validate_logo,
)
from shared.cache import NamespaceCache
from shared.env import community_namespace
from shared.models.Namespace import Namespace
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.auth import CurrentUser
from shared.security.namespace_rbac import resolve_namespace_member
from shared.security.permissions import has_required_permission

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/namespaces", tags=["namespaces"])
# Community only (registered by root.app): the built-in namespace's logo, public.
instance_router = APIRouter(prefix="/api/v1/instance", tags=["namespaces"])


# Dependencies


def _can_manage_security(user: User, name: str) -> bool:
    """
    Return True when the user can manage security settings for this namespace.

    Accepts either ``namespace:d`` (namespace admin) OR ``security:w`` (dedicated
    security permission). This allows granting fine-grained security management
    without granting full namespace admin privileges.

    Goes through ``resolve_namespace_member``: active members only, and the SSO
    gate applies (403 ``SSO authentication required`` until the session is verified).

    Note: individual users can always manage their own TOTP from their account
    settings — this only gates the namespace-level policy (require_2fa toggle).
    """
    nsp_user = resolve_namespace_member(user, name)
    if not nsp_user:
        return False

    for role in nsp_user.roles or []:
        endpoints = role.endpoints or {}
        if has_required_permission(endpoints.get("namespace"), "d"):
            return True
        if has_required_permission(endpoints.get("security"), "w"):
            return True

    return False


def _settings(namespace: Namespace) -> NamespaceSettingsResponse:
    return NamespaceSettingsResponse(
        require_2fa=namespace.require_2fa,
        display_name=namespace.display_name,
        has_logo=bool(namespace.logo_etag),
        logo_version=namespace.logo_etag,
    )


def _require_branding_admin(name: str, user, db: Session) -> Namespace:
    """The namespace, if the caller may edit its settings (same rule as the 2FA policy)."""
    namespace = db.query(Namespace).filter_by(name=name).first()
    if not namespace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")
    if not _can_manage_security(user, name):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Workspace settings permission required (security:w or namespace admin)",
        )
    return namespace


_LOGO_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
}


def _logo_response(namespace: Namespace, request: Request, cache: str) -> Response:
    if not namespace.logo_etag or not namespace.logo_data:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No logo")
    etag = f'"{namespace.logo_etag}"'
    headers = {**_LOGO_HEADERS, "Cache-Control": cache, "ETag": etag}
    sent = {
        t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(",")
    }
    if etag in sent or "*" in sent:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(namespace.logo_data, media_type=namespace.logo_content_type, headers=headers)


@router.get("", response_model=UserNamespacesResponse)
def get_user_namespaces(user: CurrentUser, db: RootDB):
    """Get namespaces for current user with caching."""
    # Try to get from cache first
    cached_namespaces = NamespaceCache.get_user_namespaces(user.id)
    if cached_namespaces:
        logger.debug("namespaces.cache_hit_user_namespaces", user_id=user.id)
        return {"data": cached_namespaces}

    # Cache miss (or stale empty cache) - get fresh memberships from database
    current_user = (
        db.query(User).options(joinedload(User.namespaces)).filter(User.id == user.id).first()
    )
    if not current_user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")

    namespaces = [ns.name for ns in current_user.namespaces]

    if cached_namespaces == [] and namespaces:
        logger.info(
            "namespaces.healed_stale_empty_namespace_cache",
            user_id=user.id,
            namespaces=len(namespaces),
        )

    # Cache the result
    NamespaceCache.set_user_namespaces(user.id, namespaces)
    logger.debug("namespaces.cached_user_namespaces", user_id=user.id, count=len(namespaces))

    return {"data": namespaces}


# ── Namespace settings (root-admin access) ────────────────────────────────
#
# Preferred endpoint for tenant-scoped access:
#   GET  /api/v1/security?namespace=<name>   (security:r — any member)
#   PATCH /api/v1/security?namespace=<name>  (security:w — admin/delegated)
#
# These root-level routes remain for root-admin tooling (no tenant JWT needed).


@router.get("/{name}/settings", response_model=NamespaceSettingsResponse)
def get_namespace_settings(
    name: str,
    user: CurrentUser,
    db: RootDB,
):
    """Return security settings for a namespace.  Requires namespace membership.

    .. deprecated::
        Use ``GET /api/v1/security?namespace=<name>`` on the Tenant API for
        permission-aware access.  This route remains available for root-admin
        tooling where a tenant JWT is not available.
    """
    namespace = db.query(Namespace).filter_by(name=name).first()
    if not namespace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")

    # Any member can read settings; write requires admin
    if namespace not in user.namespaces:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    return _settings(namespace)


@router.patch("/{name}/settings", response_model=NamespaceSettingsResponse)
def update_namespace_settings(
    name: str,
    payload: NamespaceSettingsUpdate,
    request: Request,
    user: CurrentUser,
    db: RootDB,
):
    """Update security settings for a namespace.  Requires ``security:w`` or namespace admin.

    .. deprecated::
        Use ``PATCH /api/v1/security?namespace=<name>`` on the Tenant API.
        That endpoint enforces the ``security`` IAM permission automatically.
        This root-level route remains available for backward compatibility.
    """
    namespace = db.query(Namespace).filter_by(name=name).first()
    if not namespace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")

    if not _can_manage_security(user, name):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Security management permission required (security:w or namespace admin)",
        )

    if payload.require_2fa is not None:
        namespace.require_2fa = payload.require_2fa

    if payload.display_name is not None:
        try:
            new_name = clean_display_name(payload.display_name)
        except BrandingError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)
            ) from e
        if new_name != namespace.display_name:
            audit_events.record(
                db,
                user,
                "namespace.display_name_changed",
                "namespace",
                name,
                {"from": namespace.display_name, "to": new_name},
                request,
            )
            namespace.display_name = new_name

    db.commit()
    logger.info(
        "namespaces.namespace_settings_updated_require_2",
        name=name,
        require_2fa=namespace.require_2fa,
        user=user.name,
    )
    return _settings(namespace)


# ── Logo ──────────────────────────────────────────────────────────────────


@router.get("/{name}/logo")
def get_namespace_logo(name: str, request: Request, user: CurrentUser, db: RootDB):
    """The workspace logo. Members only."""
    namespace = db.query(Namespace).filter_by(name=name).first()
    if not namespace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")
    if namespace not in user.namespaces:
        # 404, like an unknown name: a non-member cannot probe which workspaces exist.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")
    return _logo_response(namespace, request, "private, max-age=300")


@router.put("/{name}/logo", response_model=NamespaceSettingsResponse)
def put_namespace_logo(
    name: str, file: UploadFile, request: Request, user: CurrentUser, db: RootDB
):
    """Upload the workspace logo: PNG or JPEG, up to 512 KB and 1024x1024."""
    # Refuse an oversized body from its declared length (multipart overhead allowed).
    if int(request.headers.get("content-length") or 0) > LOGO_MAX_BYTES + 64 * 1024:
        raise HTTPException(status_code=413, detail="Logo is too large")
    namespace = _require_branding_admin(name, user, db)
    data = file.file.read(LOGO_MAX_BYTES + 1)
    try:
        content_type, data, etag = validate_logo(data)
    except BrandingError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    namespace.logo_data = data
    namespace.logo_content_type = content_type
    namespace.logo_etag = etag
    namespace.logo_updated_at = func.now()
    audit_events.record(
        db, user, "namespace.logo_changed", "namespace", name, {"etag": etag}, request
    )
    db.commit()
    db.refresh(namespace)
    return _settings(namespace)


@router.delete("/{name}/logo", response_model=NamespaceSettingsResponse)
def delete_namespace_logo(name: str, request: Request, user: CurrentUser, db: RootDB):
    """Remove the workspace logo."""
    namespace = _require_branding_admin(name, user, db)
    if namespace.logo_etag:
        namespace.logo_data = None
        namespace.logo_content_type = None
        namespace.logo_etag = None
        namespace.logo_updated_at = None
        audit_events.record(db, user, "namespace.logo_removed", "namespace", name, None, request)
        db.commit()
    return _settings(namespace)


@instance_router.get("/logo")
def get_instance_logo(request: Request, db: RootDB):
    """Community only: the built-in namespace's logo, public (login page)."""
    namespace = db.query(Namespace).filter_by(name=community_namespace()).first()
    if not namespace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No logo")
    return _logo_response(namespace, request, "public, max-age=300")
