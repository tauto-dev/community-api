"""
Projects routes for tenant API — create, update, delete and actions.

Reads (list/detail) live in ``projects.py``; the write logic lives in
``tenant/services/project_service.py``.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, status

from shared.database.session import get_db_session
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    MessageResponse,
    NamedMessageResponse,
)
from tenant.schemas.projects import ProjectCreateForm, ProjectUpdateForm
from tenant.services import project_service
from tenant.utils.auth_context import NamespaceAuth

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


@router.post("", response_model=NamedMessageResponse, status_code=status.HTTP_201_CREATED)
def create_project(ctx: NamespaceAuth, data: Annotated[ProjectCreateForm, Form()]):
    """Create a new project."""
    for db in get_db_session(ctx.namespace):
        project_service.create_project(
            db,
            name=data.name,
            description=data.description,
            url=data.url,
            branch=data.branch,
            path=data.path,
            credential=data.credential,
            galaxy_credential=data.galaxy_credential,
            user=ctx.user.name or "",
        )
    return {"message": "Project created", "name": data.name}


async def _galaxy_submitted(request: Request) -> bool:
    """Whether the form carried ``galaxy_credential``, even empty: the parsed
    model reads an empty field as omitted."""
    return "galaxy_credential" in await request.form()


@router.post("/{name}", response_model=MessageResponse)
def update_project(
    name: str,
    ctx: NamespaceAuth,
    data: Annotated[ProjectUpdateForm, Form()],
    galaxy_submitted: Annotated[bool, Depends(_galaxy_submitted)],
):
    """Update an existing project.

    Omitting ``galaxy_credential`` keeps it; sending it empty clears it.
    """
    for db in get_db_session(ctx.namespace):
        project_service.update_project(
            db,
            name,
            new_name=data.name,
            description=data.description,
            url=data.url,
            branch=data.branch,
            path=data.path,
            credential=data.credential,
            galaxy_credential=(data.galaxy_credential or "") if galaxy_submitted else None,
            user=ctx.user.name or "",
        )
    return {"message": "Project updated successfully"}


@router.delete(
    "/bulk",
    response_model=BulkDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete multiple projects by name",
)
def bulk_delete_projects(
    body: BulkDeleteRequest,
    ctx: NamespaceAuth,
) -> BulkDeleteResponse:
    """Delete multiple projects in one request.

    Returns a list of deleted project names and a map of any errors encountered.
    """
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for db in get_db_session(ctx.namespace):
        deleted, errors = project_service.delete_projects(db, body.names)
    return BulkDeleteResponse(deleted=deleted, errors=errors)


@router.delete("/{name}", response_model=MessageResponse)
def delete_project(
    name: str,
    ctx: NamespaceAuth,
):
    """Delete a project."""
    for db in get_db_session(ctx.namespace):
        project_service.delete_project(db, name)
    return {"message": "Project deleted"}


@router.delete("", response_model=MessageResponse)
def delete_all_projects(
    ctx: NamespaceAuth,
):
    """Delete all projects."""
    for db in get_db_session(ctx.namespace):
        project_service.delete_all_projects(db)
    return {"message": "Projects deleted successfully"}
