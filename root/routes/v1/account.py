"""Password changes for the signed-in user, confirmed by an emailed one-time code.
The OTP purposes shared by the account routes live here too."""

from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, status

from root.dependencies import RootDB
from root.schemas.common import MessageResponse, PasswordChangeResponse
from root.services import account_security
from shared.cache.rate_limit_deps import RateLimitDep, enforce_limit
from shared.env import is_community
from shared.security.auth import CurrentUser

router = APIRouter(prefix="/api/v1/users/me", tags=["account"])


_PURPOSE_PASSWORD = account_security.PURPOSE_PASSWORD


_PURPOSE_SET_PASSWORD = account_security.PURPOSE_SET_PASSWORD


_PURPOSE_EMAIL = account_security.PURPOSE_EMAIL


# ---------------------------------------------------------------------------
# Password change (requires knowing the current password)
# ---------------------------------------------------------------------------


def community_password_limit(user_id: int) -> None:
    """Community: the password (and TOTP) is the only barrier on these routes, so
    guesses are capped per user, as strictly as login, and fail closed."""
    enforce_limit(f"pwconfirm-user:{user_id}", 5, 300, fail_closed=True)


def _no_verify_in_community() -> None:
    if is_community():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


@router.post(
    "/change-password", response_model=PasswordChangeResponse, response_model_exclude_none=True
)
def request_password_change(
    user: CurrentUser,
    db: RootDB,
    _rate_limit: RateLimitDep,
    current_password: str = Form(...),
    new_password: str = Form(...),
    totp_code: str | None = Form(None),
):
    """
    Step 1: Validate current password and new password strength, then send an
    OTP to the user's current email address for confirmation.
    Only available for users who have a local password (has_local_password=True).
    OAuth users should use the /set-password endpoint instead.
    """
    if is_community():
        community_password_limit(user.id)
        account_security.change_password_now(db, user.id, current_password, new_password, totp_code)
        return {"message": "Password changed", "verification_required": False}
    account_security.request_password_change(db, user.id, current_password, new_password)
    return {"message": account_security.CODE_SENT}


@router.post("/change-password/verify", response_model=MessageResponse)
def verify_password_change(
    user: CurrentUser,
    db: RootDB,
    _rate_limit: RateLimitDep,
    code: str = Form(...),
):
    """
    Step 2: Verify the OTP and apply the new password.
    """
    _no_verify_in_community()
    account_security.confirm_password(db, user.id, _PURPOSE_PASSWORD, code)
    return {"message": "Your password has been updated successfully."}
