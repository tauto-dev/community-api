"""Community only: what the invite page shows before the invitee signs up."""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from root.dependencies import RootDB
from root.models.Invitation import Invitation
from root.schemas.invitations import InvitationPreview
from shared.cache.rate_limit_deps import RateLimitDep

router = APIRouter(prefix="/api/v1/invitations", tags=["invitations"])


class PreviewRequest(BaseModel):
    token: str


@router.post("/preview", response_model=InvitationPreview)
def preview_invitation(body: PreviewRequest, db: RootDB, _rate_limit: RateLimitDep):
    """Public. Unknown, used and expired tokens all answer the same 404.

    POST body, not a path: request paths are logged and traced, the token is a credential.
    """
    inv = db.query(Invitation).filter_by(token=body.token).first()
    expires_at = inv.expires_at if inv else None
    if expires_at is not None and expires_at.tzinfo is None:  # SQLite drops the offset
        expires_at = expires_at.replace(tzinfo=UTC)
    if inv is None or inv.used or expires_at is None or expires_at < datetime.now(UTC):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="invitation_invalid")
    return {"invited_name": inv.invited_name, "expires_at": expires_at.isoformat()}
