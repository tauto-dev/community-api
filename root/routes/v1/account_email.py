"""Changing the signed-in user's email address, confirmed by a code sent to the new address."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Form, HTTPException, status
from sqlalchemy import func

from root.dependencies import RootDB
from root.models import User
from root.models.Invitation import Invitation
from root.routes.v1 import account
from root.schemas.common import MessageResponse
from shared.cache import NamespaceCache
from shared.cache.rate_limit_deps import RateLimitDep
from shared.email.service import (
    send_email_changed_notification,
    send_otp_email_change_email,
)
from shared.env import is_community
from shared.observability.logging import get_logger
from shared.security.auth import CurrentUser
from shared.security.otp import generate_otp, verify_otp
from shared.security.passwords import verify_password

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/users/me", tags=["account"])


# ---------------------------------------------------------------------------
# Email change
# ---------------------------------------------------------------------------


@router.post("/change-email", response_model=MessageResponse)
def request_email_change(
    user: CurrentUser,
    db: RootDB,
    _rate_limit: RateLimitDep,
    new_email: str = Form(...),
    current_password: str | None = Form(None),
):
    """
    Step 1: Validate the new email is available and send an OTP to the *new*
    address to confirm ownership.
    """
    new_email = new_email.strip().lower()

    if "@" not in new_email or len(new_email) > 128:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid email address format",
        )

    db_user = db.query(User).filter_by(id=user.id).first()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if new_email == db_user.email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New email must be different from the current email",
        )

    if db.query(User).filter_by(email=new_email).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That email address is already in use",
        )

    if is_community():
        account.community_password_limit(user.id)
        if not verify_password(current_password or "", db_user.password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect"
            )
        reserved = (
            db.query(Invitation)
            .filter(
                func.lower(Invitation.invited_name) == new_email,
                Invitation.used.is_(False),
                Invitation.expires_at > datetime.now(UTC),
            )
            .first()
        )
        if reserved:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="email_reserved_by_invitation"
            )
        db_user.email = new_email
        db_user.email_verified = True
        db_user.token_version = (db_user.token_version or 0) + 1
        db.commit()
        NamespaceCache.invalidate_user(user.id)
        logger.info("account.email_changed", user=user.name)
        return {"message": "Email changed"}

    # Store old email in extra so we can notify it after verification
    try:
        code = generate_otp(
            account._PURPOSE_EMAIL,
            new_email,
            user_id=user.id,
            extra={"old_email": db_user.email},
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc

    sent = send_otp_email_change_email(to=new_email, code=code)
    if not sent:
        logger.warning("account.email_change_otp_delivery_failed", user=user.name)

    return {"message": "A verification code has been sent to your new email address."}


@router.post("/change-email/verify", response_model=MessageResponse)
def verify_email_change(
    user: CurrentUser,
    db: RootDB,
    _rate_limit: RateLimitDep,
    new_email: str = Form(...),
    code: str = Form(...),
):
    """
    Step 2: Verify the OTP sent to the new email address, apply the change,
    and send a notification to the old address.
    """
    if is_community():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    new_email = new_email.strip().lower()

    db_user = db.query(User).filter_by(id=user.id).first()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    try:
        payload = verify_otp(account._PURPOSE_EMAIL, new_email, code.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    # Validate user_id in payload matches the authenticated user
    if payload.get("user_id") != user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Session mismatch — please start the email change again",
        )

    # Double-check the new email is still available
    if db.query(User).filter_by(email=new_email).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That email address is already in use",
        )

    old_email = db_user.email
    db_user.email = new_email
    db_user.email_verified = True  # OTP to new address proves ownership
    db_user.token_version = (db_user.token_version or 0) + 1  # Invalidate prior JWTs
    db.commit()

    # Notify old address (best-effort)
    send_email_changed_notification(to=old_email, new_email=new_email)

    NamespaceCache.invalidate_user(user.id)
    logger.info("account.email_changed", user=user.name, old_email=old_email, new_email=new_email)
    return {"message": "Your email address has been updated successfully."}
