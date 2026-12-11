"""Listing, reading, updating and revoking API tokens."""

import json

from fastapi import APIRouter, Form, HTTPException, Query, status

from root.routes.v1 import tokens as token_routes
from root.schemas import (
    APITokenDetailResponse,
    APITokenListResponse,
    MessageResponse,
)
from root.services.permissions_catalog import (
    HIDDEN_PERMISSIONS,
)
from root.services.token_permissions import (
    get_namespace_token_permissions,
    validate_requested_permissions,
)
from shared.models.APIToken import APIToken
from shared.observability.logging import get_logger
from shared.security.auth import CurrentUser

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/tokens", tags=["api-tokens"])


@router.get("", response_model=APITokenListResponse)
def list_tokens(
    user: CurrentUser,
    db: token_routes.RootDB,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
):
    """
    List all API tokens for the current user.
    Tokens are sorted by creation date (newest first).
    """
    try:
        query = db.query(APIToken).filter(APIToken.user_id == user.id)
        total_count = query.count()

        tokens = (
            query.order_by(APIToken.createdAt.desc())
            .limit(page_size)
            .offset((page - 1) * page_size)
            .all()
        )

        return {
            "data": [
                {
                    "id": t.id,
                    "name": t.name,
                    "description": t.description,
                    "namespace_id": t.namespace_id,
                    "namespace_name": t.namespace.name if t.namespace else None,
                    "permissions": {
                        k: v
                        for k, v in t.get_permissions_dict().items()
                        if k not in HIDDEN_PERMISSIONS
                    },
                    "token_last_chars": t.token_last_chars,
                    "is_mcp": t.oauth_client_id is not None,
                    "is_active": t.is_active,
                    "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None,
                    "expires_at": t.expires_at.isoformat() if t.expires_at else None,
                    "createdAt": t.createdAt.isoformat(),
                }
                for t in tokens
            ],
            "meta": {
                "total_count": total_count,
                "page": page,
                "page_size": page_size,
            },
        }
    except Exception as e:
        logger.error("tokens.error_listing_api_tokens", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to list API tokens"
        ) from e


@router.get("/{token_id}", response_model=APITokenDetailResponse)
def get_token(
    token_id: int,
    user: CurrentUser,
    db: token_routes.RootDB,
):
    """Get details of a specific API token."""
    try:
        token = (
            db.query(APIToken).filter(APIToken.id == token_id, APIToken.user_id == user.id).first()
        )

        if not token:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")

        return {
            "data": {
                "id": token.id,
                "name": token.name,
                "description": token.description,
                "namespace_id": token.namespace_id,
                "namespace_name": token.namespace.name if token.namespace else None,
                "permissions": {
                    k: v
                    for k, v in token.get_permissions_dict().items()
                    if k not in HIDDEN_PERMISSIONS
                },
                "token_last_chars": token.token_last_chars,
                "is_mcp": token.oauth_client_id is not None,
                "is_active": token.is_active,
                "last_used_at": token.last_used_at.isoformat() if token.last_used_at else None,
                "expires_at": token.expires_at.isoformat() if token.expires_at else None,
                "createdAt": token.createdAt.isoformat(),
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error("tokens.error_getting_api_token", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to get API token"
        ) from e


@router.put("/{token_id}", response_model=MessageResponse)
def update_token(
    token_id: int,
    user: CurrentUser,
    db: token_routes.RootDB,
    name: str | None = Form(None),
    description: str | None = Form(None),
    permissions: str | None = Form(
        None, description="JSON object of permissions: {resource: [actions]}"
    ),
    is_active: bool | None = Form(None),
):
    """
    Update an API token.
    Can update name, description, permissions, and active status.
    Cannot update the token value itself (for security).
    Permissions format: {"projects": ["read", "write"], "hosts": ["read"]}
    """
    try:
        token = (
            db.query(APIToken).filter(APIToken.id == token_id, APIToken.user_id == user.id).first()
        )

        if not token:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")

        # Update fields if provided
        if name is not None:
            token.name = name

        if description is not None:
            token.description = description

        if permissions is not None:
            # Parse JSON permissions
            try:
                permission_dict = json.loads(permissions) if permissions else {}
            except json.JSONDecodeError as exc:
                raise ValueError("Invalid permissions format. Must be valid JSON.") from exc

            # Validate permissions
            available_permissions = {
                resource: actions
                for resource, actions in get_namespace_token_permissions(
                    user, token.namespace
                ).items()
                if resource not in HIDDEN_PERMISSIONS
            }
            validated_permissions = validate_requested_permissions(
                permission_dict, available_permissions
            )
            if not validated_permissions:
                raise ValueError(
                    "Permissions are required. Please select at least one resource with actions."
                )

            token.set_permissions(validated_permissions)

        if is_active is not None:
            token.is_active = is_active

        db.commit()
        logger.info("tokens.api_token_updated", user=user.name, token=token.name)

        return {"message": "Token updated successfully"}

    except PermissionError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        logger.error("tokens.error_updating_api_token", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to update API token"
        ) from e


@router.delete("/{token_id}", response_model=MessageResponse)
def revoke_token(
    token_id: int,
    user: CurrentUser,
    db: token_routes.RootDB,
):
    """
    Revoke/delete an API token.
    The token becomes immediately unusable.
    """
    try:
        token = (
            db.query(APIToken).filter(APIToken.id == token_id, APIToken.user_id == user.id).first()
        )

        if not token:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")

        db.delete(token)
        db.commit()
        logger.info("tokens.api_token_revoked", user=user.name, token=token.name)

        return {"message": "Token revoked successfully"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error("tokens.error_revoking_api_token", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to revoke API token"
        ) from e
