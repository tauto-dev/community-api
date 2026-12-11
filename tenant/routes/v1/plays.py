"""
Plays routes for tenant API.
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
from tenant.models.Play import Play
from tenant.schemas.plays import AnsibleVersionsResponse, PlayOut, PlaySummary
from tenant.services.ansible_images import get_ansible_images
from tenant.utils.auth_context import NamespaceAuth

logger = get_logger(__name__)


router = APIRouter(prefix="/api/v1/plays", tags=["plays"])


@router.get("", response_model=PaginatedResponse[PlaySummary])
def get_all_plays(
    ctx: NamespaceAuth,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None),
    sort_by: str = Query("createdAt"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """Get all plays."""
    for db in get_db_session(ctx.namespace):
        query = db.query(Play)

        if search:
            query = query.filter(
                or_(
                    Play.name.ilike(f"%{search}%"),
                    Play.description.ilike(f"%{search}%"),
                )
            )

        total_count = query.count()

        if total_count == 0:
            return {
                "data": [],
                "meta": {"total_count": 0, "page": page, "page_size": page_size},
            }

        query = apply_sort(query, Play, sort_by, order, allowed=PlaySummary.model_fields)

        plays: list[Play] = query.limit(page_size).offset((page - 1) * page_size).all()

        serialized_plays = serialize(plays, include=PlaySummary.model_fields)

        return {
            "data": serialized_plays,
            "meta": {
                "total_count": total_count,
                "page": page,
                "page_size": page_size,
            },
        }


# Declared before /{name} so the literal path is not captured by the param route.
@router.get("/ansible-versions", response_model=AnsibleVersionsResponse)
def get_ansible_versions(ctx: NamespaceAuth):
    """List configured Ansible runner version labels; first entry is the default."""
    return {"data": list(get_ansible_images())}


@router.get("/{name}", response_model=DataResponse[PlayOut])
def get_play(
    name: str,
    ctx: NamespaceAuth,
):
    """Get a specific play."""
    for db in get_db_session(ctx.namespace):
        play = db.query(Play).filter_by(name=name).first()
        if not play:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Play not found")

        data = serialize(play, include=PlayOut.model_fields)
        assert isinstance(data, dict)  # one model in, one dict out
        # The key itself never leaves the API (only once, when it is made).
        data["callback_enabled"] = bool(play.host_config_key)
        return {"data": data}
