"""
Namespace users routes for tenant API.
FastAPI implementation.
"""

from typing import cast

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy.orm import joinedload, selectinload

from shared.database.serializer import serialize
from shared.database.session import get_db_session
from shared.database.sorting import apply_sort
from shared.models.NamespaceUser import NamespaceUser
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.auth import get_root_db_session
from shared.web.schemas import (
    DataResponse,
    PaginatedResponse,
)
from tenant.schemas.users import MyProfileOut, NamespaceUserOut, NamespaceUserSummary
from tenant.utils.auth_context import NamespaceAuth, NamespaceMemberAuth

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/users", tags=["users"])


@router.get("", response_model=PaginatedResponse[NamespaceUserSummary])
def get_all_users(
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None),
    sort_by: str = Query("id"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """Get all users in namespace."""
    for db in get_db_session(ctx.namespace):
        query = db.query(NamespaceUser)

        if search:
            query = query.filter(NamespaceUser.name.ilike(f"%{search}%"))

        total_count = query.count()

        if total_count == 0:
            return {
                "data": [],
                "meta": {"total_count": 0, "page": page, "page_size": page_size},
            }

        query = apply_sort(
            query,
            NamespaceUser,
            sort_by,
            order,
            allowed=NamespaceUserSummary.model_fields,
            default="id",
        )

        users: list[NamespaceUser] = (
            query.options(selectinload(NamespaceUser.roles))
            .limit(page_size)
            .offset((page - 1) * page_size)
            .all()
        )

        serialized_users = cast(
            list[dict], serialize(users, include=NamespaceUserSummary.model_fields)
        )

        # SSO-managed badge: batch-lookup root User.oauth_provider by name
        # (one query, not N+1) — an admin has no other way to tell which
        # namespace members are IdP-provisioned vs local.
        names = [u["name"] for u in serialized_users if u.get("name")]
        oauth_by_name: dict[str, str | None] = {}
        if names:
            for root_db in get_root_db_session():
                oauth_by_name = dict(
                    root_db.query(User.name, User.oauth_provider).filter(User.name.in_(names)).all()
                )
        for item in serialized_users:
            item["ssoManaged"] = bool(oauth_by_name.get(item["name"]))

        return {
            "data": serialized_users,
            "meta": {
                "total_count": total_count,
                "page": page,
                "page_size": page_size,
            },
        }


@router.get("/me", response_model=DataResponse[MyProfileOut])
def get_current_namespace_user(
    ctx: NamespaceMemberAuth,
):
    """
    Get the currently authenticated user's profile within the namespace.
    Returns full role objects including endpoint permissions.
    No specific permission required — any namespace member can call this.
    """
    nsp_user: NamespaceUser = ctx.user
    roles = []
    for role in nsp_user.roles:
        roles.append(
            {
                "name": role.name,
                "endpoints": role.endpoints or {},
            }
        )

    return {
        "data": {
            "id": nsp_user.id,
            "name": nsp_user.name,
            "roles": roles,
        }
    }


@router.get("/{name}", response_model=DataResponse[NamespaceUserOut])
def get_user(
    name: str,
    ctx: NamespaceAuth,
):
    """Get a specific namespace user."""
    for db in get_db_session(ctx.namespace):
        nsp_user = (
            db.query(NamespaceUser)
            .options(joinedload(NamespaceUser.roles))
            .filter_by(name=name)
            .first()
        )

        if not nsp_user:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

        return {
            "data": {
                "id": nsp_user.id,
                "name": nsp_user.name,
                "roles": [r.name for r in nsp_user.roles],
            }
        }
