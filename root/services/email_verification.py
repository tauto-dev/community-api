"""Confirm a new account's email with a one-time code.

Register sends the code; a password login on an unverified account sends a
fresh one and is refused until the code is entered. Email-code and social
sign-in prove the address on their own and mark it verified too.
"""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from shared.email.service import send_otp_verify_email
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.otp import generate_otp, verify_otp

logger = get_logger(__name__)

PURPOSE = "verify_email"
NOT_VERIFIED = "email_not_verified"


def send_code(user: User) -> None:
    """Email *user* a verification code; quietly skipped during the resend cooldown."""
    try:
        code = generate_otp(PURPOSE, user.email, user_id=user.id)
    except ValueError:
        logger.info("email_verification.cooldown", user=user.id)
        return
    if not send_otp_verify_email(to=user.email, code=code):
        logger.warning("email_verification.delivery_failed", user=user.id)


def confirm(db: Session, email: str, code: str) -> User:
    """Mark the account verified if *code* is the one sent to it, else 400."""
    try:
        payload = verify_otp(PURPOSE, email, code)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    user = db.query(User).filter_by(email=email).first()
    # The code is bound to the account it was sent to: a re-registered email gets a new id.
    if not user or user.id != payload.get("user_id"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Code not found or expired"
        )

    if not user.email_verified:
        user.email_verified = True
        db.commit()
    logger.info("email_verification.confirmed", user=user.id)
    return user
