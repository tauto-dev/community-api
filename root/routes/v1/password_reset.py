"""Community: admin-issued password-reset links."""

from datetime import datetime

from fastapi import APIRouter, Form
from pydantic import BaseModel

from root.dependencies import RootDB
from root.schemas.common import MessageResponse
from root.services import password_reset
from shared.cache.rate_limit_deps import RateLimitLogin
from shared.security.auth import CurrentUser

router = APIRouter(tags=["password-reset"])


class ResetLinkResponse(BaseModel):
    reset_url: str
    expires_at: datetime


@router.post("/api/v1/users/{user_id}/password-reset-link", response_model=ResetLinkResponse)
def create_reset_link(user_id: int, user: CurrentUser, db: RootDB):
    url, expires_at = password_reset.create_link(db, user, user_id)
    return ResetLinkResponse(reset_url=url, expires_at=expires_at)


@router.post("/api/v1/auth/password-reset", response_model=MessageResponse)
def reset_password(
    db: RootDB,
    _rate_limit: RateLimitLogin,
    token: str = Form(...),
    new_password: str = Form(...),
):
    password_reset.consume(db, token, new_password)
    return {"message": "Password updated"}
