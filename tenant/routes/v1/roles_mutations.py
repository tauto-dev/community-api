"""
Roles routes for tenant API — create, update, delete and actions.

Reads (list/detail) live in ``roles.py``; the write logic and the built-in role
protections live in ``tenant/services/role_service.py``.
"""

from fastapi import APIRouter, Form, status

from shared.database.session import get_db_session
from shared.security.delegation import grantable_flags
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    MessageResponse,
    NamedMessageResponse,
)
from tenant.services import role_service
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/roles", tags=["roles"])


@router.post("", response_model=NamedMessageResponse, status_code=status.HTTP_201_CREATED)
def create_role(
    ctx: NamespaceAuth,
    name: str = Form(...),
    description: str = Form(""),
    endpoints: str = Form("{}"),
):
    """Create a new role."""
    for db in get_db_session(ctx.namespace):
        role_service.create_role(
            db,
            name=name,
            description=description,
            endpoints=endpoints,
            user=ctx.user.name or "",
            grantable=grantable_flags(ctx.user.roles, ctx.api_token),
        )
    return {"message": "Role created", "name": name}


@router.post("/{name}", response_model=MessageResponse)
def update_role(
    name: str,
    ctx: NamespaceAuth,
    description: str = Form(""),
    endpoints: str = Form("{}"),
):
    """Update an existing role."""
    for db in get_db_session(ctx.namespace):
        role_service.update_role(
            db,
            name,
            description=description,
            endpoints=endpoints,
            user=ctx.user.name or "",
            grantable=grantable_flags(ctx.user.roles, ctx.api_token),
        )
    return {"message": "Role updated successfully"}


@router.delete(
    "/bulk",
    response_model=BulkDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete multiple roles by name",
)
def bulk_delete_roles(
    body: BulkDeleteRequest,
    ctx: NamespaceAuth,
) -> BulkDeleteResponse:
    """Delete multiple roles in one request.

    Built-in roles (e.g. 'admin') are skipped with an error entry.
    Returns a list of deleted role names and a map of any errors encountered.
    """
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for db in get_db_session(ctx.namespace):
        deleted, errors = role_service.delete_roles(db, body.names)
    return BulkDeleteResponse(deleted=deleted, errors=errors)


@router.delete("/{name}", response_model=MessageResponse)
def delete_role(
    name: str,
    ctx: NamespaceAuth,
):
    """Delete a role."""
    for db in get_db_session(ctx.namespace):
        role_service.delete_role(db, name)
    return {"message": "Role deleted"}


@router.delete("", response_model=MessageResponse)
def delete_all_roles(
    ctx: NamespaceAuth,
):
    """Delete all roles (except admin)."""
    for db in get_db_session(ctx.namespace):
        role_service.delete_all_roles(db)
    return {"message": "Roles deleted successfully"}
