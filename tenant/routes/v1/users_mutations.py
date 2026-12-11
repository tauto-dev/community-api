"""
Namespace users routes for tenant API — create, update, delete and actions.

Reads (list/detail) live in ``users.py``; the write logic and the roles:w
lockout guards live in ``tenant/services/namespace_user_service.py``.
"""

from fastapi import APIRouter, Form, status

from shared.database.session import get_db_session
from shared.security.delegation import grantable_flags
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    MessageResponse,
)
from tenant.services import namespace_user_service
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/users", tags=["users"])


@router.post("/{name}", response_model=MessageResponse)
def update_user(
    name: str,
    ctx: NamespaceAuth,
    roles: str = Form(""),
):
    """Update a namespace user's roles."""
    for db in get_db_session(ctx.namespace):
        namespace_user_service.update_user_roles(
            db,
            name,
            roles,
            grantable=grantable_flags(ctx.user.roles, ctx.api_token),
            namespace=ctx.namespace,
        )
    return {"message": "User updated successfully"}


@router.delete(
    "/bulk",
    response_model=BulkDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Remove multiple users from namespace by username",
)
def bulk_delete_users(
    body: BulkDeleteRequest,
    ctx: NamespaceAuth,
) -> BulkDeleteResponse:
    """Remove multiple users from a namespace in one request.

    The requesting user cannot remove themselves.
    Returns a list of removed usernames and a map of any errors encountered.
    """
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for db in get_db_session(ctx.namespace):
        deleted, errors = namespace_user_service.remove_users(
            db,
            body.names,
            namespace=ctx.namespace,
            requester=ctx.user.name,
            requester_id=ctx.user.user_id,
            grantable=grantable_flags(ctx.user.roles, ctx.api_token),
        )
    return BulkDeleteResponse(deleted=deleted, errors=errors)


@router.delete("/{name}", response_model=MessageResponse)
def delete_user(
    name: str,
    ctx: NamespaceAuth,
):
    """Remove a user from namespace."""
    for db in get_db_session(ctx.namespace):
        namespace_user_service.remove_user(
            db,
            name,
            namespace=ctx.namespace,
            requester=ctx.user.name,
            requester_id=ctx.user.user_id,
            grantable=grantable_flags(ctx.user.roles, ctx.api_token),
        )
    return {"message": "User removed from namespace"}


@router.delete("", response_model=MessageResponse)
def delete_all_users(
    ctx: NamespaceAuth,
):
    """Delete all users from namespace."""
    for db in get_db_session(ctx.namespace):
        namespace_user_service.remove_all_users(db, namespace=ctx.namespace)
    return {"message": "Users deleted successfully"}
