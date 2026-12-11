"""
Hosts routes for tenant API — create, update, delete and actions.

Reads (list/detail) live in ``hosts.py``; the write logic lives in
``tenant/services/host_service.py``.
"""

from typing import Annotated

from fastapi import APIRouter, Form, status

from shared.database.session import get_db_session
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    MessageResponse,
    NamedMessageResponse,
)
from tenant.schemas.hosts import HostCreateForm, HostUpdateForm
from tenant.services import host_service
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/hosts", tags=["hosts"])


@router.post("", response_model=NamedMessageResponse, status_code=status.HTTP_201_CREATED)
def create_host(ctx: NamespaceAuth, data: Annotated[HostCreateForm, Form()]):
    """Create a new host."""
    for db in get_db_session(ctx.namespace):
        host_service.create_host(
            db,
            name=data.name,
            description=data.description,
            target=data.ip or data.hostname,
            credential=data.credential,
            environment=data.environment,
            user=ctx.user.name or "",
        )
    return {"message": "Host created", "name": data.name}


@router.post("/{name}", response_model=MessageResponse)
def update_host(name: str, ctx: NamespaceAuth, data: Annotated[HostUpdateForm, Form()]):
    """Update an existing host."""
    for db in get_db_session(ctx.namespace):
        host_service.update_host(
            db,
            name,
            new_name=data.name,
            description=data.description,
            target=data.ip or data.hostname,
            credential=data.credential,
            environment=data.environment,
            user=ctx.user.name or "",
        )
    return {"message": "Host updated successfully"}


@router.delete(
    "/bulk",
    response_model=BulkDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete multiple hosts by name",
)
def bulk_delete_hosts(
    body: BulkDeleteRequest,
    ctx: NamespaceAuth,
) -> BulkDeleteResponse:
    """Delete multiple hosts in one request.

    Returns a list of deleted host names and a map of any errors encountered.
    """
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for db in get_db_session(ctx.namespace):
        deleted, errors = host_service.delete_hosts(db, body.names)
    return BulkDeleteResponse(deleted=deleted, errors=errors)


@router.delete("/{name}", response_model=MessageResponse)
def delete_host(
    name: str,
    ctx: NamespaceAuth,
):
    """Delete a host."""
    for db in get_db_session(ctx.namespace):
        host_service.delete_host(db, name)
    return {"message": "Host deleted"}
