"""Password authentication: email identification, registration and login."""

import os
from datetime import UTC, datetime

import bcrypt as raw_bcrypt
from fastapi import APIRouter, Form, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from root.dependencies import RootDB
from root.models import User
from root.schemas.auth import (
    IdentifyResponse,
    PartialTokenResponse,
    RegisterResponse,
    TokenResponse,
)
from root.services import email_verification
from root.services.audit_events import record_sign_in
from root.services.community_registration import register_first_or_invited
from root.services.password_login import authenticate_password
from root.services.password_login import record_auth_event as _record_auth_event
from shared.cache import NamespaceCache
from shared.cache.rate_limit_deps import RateLimitDep, RateLimitLogin
from shared.env import is_community
from shared.observability.logging import get_logger
from shared.security.two_factor import check_2fa_requirement
from shared.web.http import get_client_ip

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.post("/identify", response_model=IdentifyResponse)
def identify_email(
    db: RootDB,
    _rate_limit: RateLimitDep,
    email: str = Form(...),
):
    """
    Identify available authentication methods for an email address.

    Returns whether the account exists and which login methods are available.
    Uses constant-time behaviour to avoid email enumeration via timing attacks.
    """
    email = email.strip().lower()

    if not email or "@" not in email or len(email) > 128:
        # Return a generic "not found" shape without revealing why
        return IdentifyResponse(exists=False, has_password=False, has_otp=False, has_oauth=False)

    user: User | None = db.query(User).filter_by(email=email).first()
    otp_enabled = os.getenv("OTP_AUTH_ENABLED", "false").lower() in ("1", "true", "yes")

    if not user:
        # Constant-time: perform a dummy hash so timing is indistinguishable
        # from the branch that finds a user and inspects their password hash.
        raw_bcrypt.hashpw(b"dummy_password_for_timing", raw_bcrypt.gensalt()).decode("utf-8")
        return IdentifyResponse(exists=False, has_password=False, has_otp=False, has_oauth=False)

    return IdentifyResponse(
        exists=True,
        has_password=user.has_local_password,
        has_otp=otp_enabled and not is_community(),
        has_oauth=user.oauth_provider is not None,
    )


def _register_conflict(db: Session, email: str, name: str) -> HTTPException:
    """The 409 for a duplicate that slipped past the pre-check (a concurrent sign-up)."""
    db.rollback()
    logger.warning("auth.register_conflict", email=email, name=name)
    name_taken = (
        db.query(User).filter_by(name=name).first() is not None
        and db.query(User).filter_by(email=email).first() is None
    )
    detail = "Name already exists" if name_taken else "Email already exists"
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


@router.post(
    "/register",
    response_model=RegisterResponse | TokenResponse | PartialTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    request: Request,
    db: RootDB,
    _rate_limit: RateLimitDep,
    email: str = Form(...),
    password: str | None = Form(None),
    name: str = Form(...),
    terms_version: str | None = Form(None, max_length=32),
    invitation_token: str | None = Form(None),
):
    """
    Register a new user account.
    Password is optional — if omitted the account is passwordless and the user
    can sign in via OIDC or OTP only.
    `terms_version` is the Terms version the user accepted on the sign-up form;
    stored with the acceptance time as proof of consent.
    """
    email = email.strip().lower()
    name = name.strip()
    # Treat empty string the same as absent
    if password is not None and not password.strip():
        password = None
    community_mode = is_community()
    if community_mode and password is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Password required")

    if not email or not name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required credentials",
        )

    # Validate email format
    if "@" not in email or len(email) > 128:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid email format")

    # Validate password strength (only when a password was supplied)
    if password is not None:
        password = password.strip()
        min_pw = int(os.getenv("PASSWORD_MIN_LENGTH", "8"))
        max_pw = int(os.getenv("PASSWORD_MAX_LENGTH", "128"))
        if len(password) < min_pw or len(password) > max_pw:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Password must be between {min_pw} and {max_pw} characters",
            )
        # Guard against bcrypt 72-byte limitation
        try:
            pw_bytes = password.encode("utf-8")
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid password encoding"
            ) from exc
        if len(pw_bytes) > 72:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "Password is too long for server hashing (max 72 bytes when encoded in UTF-8). "
                    "Shorten the password or remove multi-byte characters."
                ),
            )

    # Validate name
    if len(name) < 2 or len(name) > 64:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Name must be between 2 and 64 characters",
        )

    if db.query(User).filter_by(email=email).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already exists")

    if db.query(User).filter_by(name=name).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Name already exists")

    if community_mode:
        assert password is not None
        try:
            user = register_first_or_invited(
                db, email=email, name=name, password=password, invitation_token=invitation_token
            )
        except IntegrityError as exc:
            raise _register_conflict(db, email, name) from exc
        logger.info("auth.user_registered", email=email, name=name)
        _record_auth_event("register")
        request.session.clear()
        request.session["user_id"] = user.id
        NamespaceCache.invalidate_user(user.id)
        record_sign_in(db, user, "password", get_client_ip(request))
        return check_2fa_requirement(user, db, request.app.state.secret_key)

    if password is not None:
        try:
            hashed_pw = raw_bcrypt.hashpw(password.encode("utf-8"), raw_bcrypt.gensalt()).decode(
                "utf-8"
            )
        except Exception as exc:
            logger.exception("auth.failed_hash_password_during_registration", email=email)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal error"
            ) from exc
    else:
        hashed_pw = None

    user = User(name=name, email=email, password=hashed_pw)
    if terms_version:
        user.terms_version = terms_version.strip()
        user.terms_accepted_at = datetime.now(UTC)

    try:
        db.add(user)
        db.commit()
        logger.info("auth.user_registered", email=email, name=name)
        _record_auth_event("register")
    except IntegrityError as exc:
        raise _register_conflict(db, email, name) from exc
    except Exception as exc:
        logger.exception("auth.failed_create_user_during_registration", email=email)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create user",
        ) from exc

    try:
        email_verification.send_code(user)
    except Exception:  # noqa: BLE001 — the account exists; a password login sends a new code
        logger.exception("auth.verification_code_failed", user=user.id)

    return {"message": "User created successfully", "verification_required": True}


@router.post("/login", response_model=TokenResponse | PartialTokenResponse)
def login(
    request: Request,
    db: RootDB,
    # The strict login limit (RATE_LIMIT_LOGIN per window, per client IP),
    # not the general API one: this is where passwords get guessed.
    _rate_limit: RateLimitLogin,
    email: str = Form(...),
    password: str = Form(...),
):
    """
    Login with email and password, returns JWT token.
    """
    email = email.strip().lower()

    if not email or not password:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing credentials")

    client_ip = get_client_ip(request)
    user = authenticate_password(db, email, password, client_ip)

    # Correct password, unconfirmed email: send a fresh code, no session yet.
    # Only reached with the right password, so it says nothing to a guesser.
    if not user.email_verified:
        email_verification.send_code(user)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=email_verification.NOT_VERIFIED
        )

    # Store user session in starlette session (via middleware)
    request.session.clear()
    request.session["user_id"] = user.id

    # Invalidate any cached namespace data for this user
    NamespaceCache.invalidate_user(user.id)

    secret_key = request.app.state.secret_key

    logger.info("auth.user_logged_ip", email=email, client_ip=client_ip)
    _record_auth_event("login_success")
    record_sign_in(db, user, "password", client_ip)
    return check_2fa_requirement(user, db, secret_key)
