"""
Roles routes for tenant API.
FastAPI implementation.
"""

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import or_

from shared.database.serializer import serialize
from shared.database.session import get_db_session
from shared.database.sorting import apply_sort
from shared.models.Role import Role
from shared.observability.logging import get_logger
from shared.web.schemas import (
    DataResponse,
    PaginatedResponse,
)
from tenant.schemas.roles import RoleOut, RoleSummary
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/roles", tags=["roles"])


@router.get("", response_model=PaginatedResponse[RoleSummary])
def get_all_roles(
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None),
    sort_by: str = Query("createdAt"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """Get all roles."""
    for db in get_db_session(ctx.namespace):
        query = db.query(Role)

        if search:
            query = query.filter(
                or_(
                    Role.name.ilike(f"%{search}%"),
                    Role.description.ilike(f"%{search}%"),
                )
            )

        total_count = query.count()

        if total_count == 0:
            return {
                "data": [],
                "meta": {"total_count": 0, "page": page, "page_size": page_size},
            }

        query = apply_sort(query, Role, sort_by, order, allowed=RoleSummary.model_fields)

        roles: list[Role] = query.limit(page_size).offset((page - 1) * page_size).all()

        serialized_roles = serialize(roles, include=RoleSummary.model_fields)

        return {
            "data": serialized_roles,
            "meta": {
                "total_count": total_count,
                "page": page,
                "page_size": page_size,
            },
        }


@router.get("/{name}", response_model=DataResponse[RoleOut])
def get_role(
    name: str,
    ctx: NamespaceAuth,
):
    """Get a specific role."""
    for db in get_db_session(ctx.namespace):
        role = db.query(Role).filter_by(name=name).first()
        if not role:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")

        return {"data": serialize(role, include=RoleOut.model_fields)}
