"""Deleting your own account: ``DELETE /api/v1/users/me``."""

from fastapi import APIRouter, Form, HTTPException, Request, status

from root.routes.v1 import account, users
from root.schemas.common import MessageResponse
from root.services import account_deletion
from shared.env import is_community
from shared.models.User import User
from shared.security.auth import CurrentUser
from shared.security.passwords import verify_password

router = APIRouter(prefix="/api/v1/users", tags=["users"])


@router.delete("/me", response_model=MessageResponse)
def delete_own_account(
    request: Request,
    user: CurrentUser,
    db: users.RootDB,
    password: str | None = Form(None),
):
    """
    Delete the authenticated user's account.

    Cascade behaviour:
    - Removes the NamespaceUser record (and its role associations via
      namespace_users_roles) from every tenant database the user belongs to.
    - Deletes pending invitations addressed to this user.
    - Removes user ↔ namespace associations (user_namespaces).
    - Deletes the User row from the root database.
    - Clears the server-side session.

    Resources created by the user (credentials, projects, etc.) are intentionally
    kept intact so other namespace members are not affected.
    """
    if is_community():
        account.community_password_limit(user.id)
        db_user = db.query(User).filter_by(id=user.id).first()
        if db_user is not None and not db_user.has_local_password:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="password_required")
        if db_user is not None and not verify_password(password or "", db_user.password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Password is incorrect"
            )
    account_deletion.delete_own_account(db, user)
    try:
        request.session.clear()
    except Exception:
        pass
    return {"message": "Account deleted successfully"}
