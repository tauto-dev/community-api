"""
Projects routes for tenant API.
FastAPI implementation.
"""

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import or_

from shared.database.serializer import serialize
from shared.database.session import get_db_session
from shared.database.sorting import apply_sort
from shared.observability.logging import get_logger
from shared.web.schemas import (
    DataResponse,
    PaginatedResponse,
)
from tenant.models.Project import Project
from tenant.schemas.projects import ProjectOut, ProjectSummary
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


@router.get("", response_model=PaginatedResponse[ProjectSummary])
def get_all_projects(
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None),
    sort_by: str = Query("createdAt"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """Get all projects in namespace."""
    for db in get_db_session(ctx.namespace):
        query = db.query(Project)

        if search:
            query = query.filter(
                or_(
                    Project.name.ilike(f"%{search}%"),
                    Project.description.ilike(f"%{search}%"),
                )
            )

        total_count = query.count()

        if total_count == 0:
            return {
                "data": [],
                "meta": {"total_count": 0, "page": page, "page_size": page_size},
            }

        query = apply_sort(query, Project, sort_by, order, allowed=ProjectSummary.model_fields)

        projects: list[Project] = query.limit(page_size).offset((page - 1) * page_size).all()

        return {
            "data": serialize(projects, include=ProjectSummary.model_fields),
            "meta": {
                "total_count": total_count,
                "page": page,
                "page_size": page_size,
            },
        }


@router.get("/{name}", response_model=DataResponse[ProjectOut])
def get_project(
    name: str,
    ctx: NamespaceAuth,
):
    """Get a specific project."""
    for db in get_db_session(ctx.namespace):
        project = db.query(Project).filter_by(name=name).first()
        if not project:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

        return {"data": serialize(project, include=ProjectOut.model_fields)}
