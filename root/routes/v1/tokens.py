"""API token creation and the permission / namespace pickers it needs."""

import json
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Form, HTTPException, Query, status

from root.dependencies import RootDB
from root.schemas import (
    APITokenCreateResponse,
)
from root.schemas.tokens import TokenNamespacesResponse, TokenPermissionsResponse
from root.services.api_token_issue import generate_token, resolve_token_permissions
from root.services.permissions_catalog import (
    HIDDEN_PERMISSIONS,
)
from root.services.token_permissions import get_namespace_token_permissions
from shared.models.APIToken import APIToken
from shared.models.Namespace import Namespace
from shared.observability.logging import get_logger
from shared.security.auth import CurrentUser
from shared.security.tokens import hash_token

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/tokens", tags=["api-tokens"])


# Dependencies


# Routes
# NOTE: the two routes below are deliberately sync (`def`, not `async def`).
# They do blocking work and never await, so as coroutines they would run on the
# event loop and stall every other request on the replica. As plain functions
# FastAPI runs them in its threadpool. They manage their own sessions inline
# (or touch only eager-loaded attributes), so threadpool execution is safe here
# (sessions are request-scoped, see `shared.database.session.get_db_session`).
@router.get("/permissions", response_model=TokenPermissionsResponse, tags=["api-tokens"])
def get_permissions(
    user: CurrentUser,
    namespace_id: int = Query(..., ge=1),
):
    """
    Get available permissions for API tokens based on user's roles.

    Returns the exact resource actions the user can delegate in the selected
    namespace.
    """
    namespace = next((item for item in user.namespaces if item.id == namespace_id), None)
    if namespace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found or access denied",
        )

    permissions = get_namespace_token_permissions(user, namespace)
    return {
        "permissions": {
            resource: actions
            for resource, actions in permissions.items()
            if resource not in HIDDEN_PERMISSIONS
        },
    }


@router.get("/namespaces", response_model=TokenNamespacesResponse, tags=["api-tokens"])
def get_user_namespaces(user: CurrentUser):
    """
    Get list of namespaces the user belongs to.
    Used for selecting which namespace the token will be scoped to.
    """
    namespaces = [{"id": ns.id, "name": ns.name} for ns in user.namespaces]
    return {"namespaces": namespaces}


@router.post("", response_model=APITokenCreateResponse, status_code=status.HTTP_201_CREATED)
def create_token(
    user: CurrentUser,
    db: RootDB,
    name: str = Form(..., min_length=1, max_length=128),
    namespace_id: int = Form(..., description="Namespace ID the token is scoped to"),
    permissions: str = Form(..., description="JSON object of permissions: {resource: [actions]}"),
    description: str | None = Form(default=None, max_length=500),
    # 90 days unless the client says otherwise; 0 is an explicit "never expires"
    # (the customer app's switch), so a client that sends nothing gets a bounded token.
    expires_in_days: int = Form(
        default=90, ge=0, le=365, description="Days until expiry, 1-365; 0 = never expires"
    ),
):
    """
    Create a new API token for the current user.

    The token is only returned once at creation time.
    Users must save it immediately as it cannot be retrieved later.

    Permissions are required and determine which resources and actions the token can perform.
    Format: {"projects": ["read", "write"], "hosts": ["read"]}
    """
    try:
        # Verify the user has access to the namespace
        namespace = db.query(Namespace).filter(Namespace.id == namespace_id).first()
        if not namespace:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")

        if namespace not in user.namespaces:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have access to this namespace",
            )

        # Parse permissions JSON
        try:
            permission_dict = json.loads(permissions) if permissions else {}
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid permissions format. Must be valid JSON.") from exc

        validated_permissions = resolve_token_permissions(user, namespace, permission_dict)

        # Generate secure token
        token = generate_token()
        token_hash = hash_token(token)
        token_last_chars = token[-8:]

        # Calculate expiration
        expires_at = None
        if expires_in_days:
            expires_at = datetime.now(UTC) + timedelta(days=expires_in_days)

        # Create API token record
        api_token = APIToken(
            user_id=user.id,
            namespace_id=namespace_id,
            name=name.strip(),
            token_hash=token_hash,
            token_last_chars=token_last_chars,
            description=description.strip() if description else None,
            permissions=validated_permissions,
            is_active=True,
            expires_at=expires_at,
        )

        db.add(api_token)
        db.commit()
        db.refresh(api_token)

        logger.info(
            "tokens.api_token_created",
            user=user.name,
            token=name,
            namespace=namespace.name,
        )

        # Filter hidden permissions from response
        visible_perms = {
            k: v for k, v in api_token.get_permissions_dict().items() if k not in HIDDEN_PERMISSIONS
        }

        return {
            "id": api_token.id,
            "name": api_token.name,
            "description": api_token.description,
            "namespace_id": api_token.namespace_id,
            "namespace_name": namespace.name,
            "permissions": visible_perms,
            "token": token,  # Only returned here
            "token_last_chars": api_token.token_last_chars,
            "is_active": api_token.is_active,
            "expires_at": api_token.expires_at.isoformat() if api_token.expires_at else None,
            "createdAt": api_token.createdAt.isoformat(),
        }

    except PermissionError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        logger.error("tokens.error_creating_api_token", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create API token"
        ) from e
