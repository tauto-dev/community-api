"""Internal route (X-Internal-Secret): the tenant API removes a community member by
deleting their account here, because only root holds the account-deletion service."""

from fastapi import APIRouter, HTTPException, Query, status

from root.dependencies import RootDB
from root.services import account_deletion, audit_events
from shared.models.User import User
from shared.security.auth import InternalAuth

router = APIRouter(prefix="/internal/v1/community", tags=["internal"])


@router.delete("/users/{user_id}")
def delete_member_account(
    user_id: int, db: RootDB, _: InternalAuth, actor_id: int | None = Query(None)
):
    """Same cleanup as self-deletion. 404 ``user_not_found``; 409 ``last_admin``.

    ``actor_id`` is the member who asked for the removal: trusted because only the
    tenant API holds the internal secret. It is audited with the deletion.
    """
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user_not_found")
    audit_events.record(
        db,
        db.get(User, actor_id) if actor_id is not None else None,
        "community.member_removed",
        "user",
        user_id,
        {"removed": user.name},
    )
    account_deletion.delete_own_account(db, user, removed_by_admin=True)
    return {"deleted": True}
