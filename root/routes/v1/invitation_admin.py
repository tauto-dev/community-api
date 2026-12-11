"""Listing and cancelling invitations."""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from root.models.Invitation import Invitation
from root.routes.v1 import invitations as invitation_routes
from root.schemas.common import MessageResponse
from root.schemas.invitations import (
    InvitationListItem,
    PendingInvitation,
    PendingInvitationsResponse,
)
from root.services import community
from shared.database.serializer import serialize
from shared.database.session import session_scope
from shared.database.sorting import apply_sort
from shared.env import is_community
from shared.models.Namespace import Namespace
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.auth import CurrentUser
from shared.web.schemas import (
    BulkDeleteRequest,
    BulkDeleteResponse,
    PaginatedResponse,
)

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/invitations", tags=["invitations"])


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)  # SQLite drops the offset


def _authorize_invitation_removal(db: Session, invitation: Invitation, user: User) -> None:
    """Raise HTTPException unless `user` may remove `invitation`.

    Allowed for the invitation's own recipient, or a namespace member with
    invitation write access. Removing the row (pending or already-accepted)
    never touches namespace membership — that lives on `User.namespaces` /
    `NamespaceUser`, set during accept_invitation and untouched here.
    """
    if invitation.invited_name in {user.name, user.email} or (
        invitation.invited_name.lower() == user.email.lower()
    ):
        return

    namespace = db.query(Namespace).filter_by(name=invitation.namespace_name).first()
    if not namespace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")

    current_user = db.query(User).filter_by(id=user.id).first()
    assert current_user is not None
    if namespace not in current_user.namespaces:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    assert namespace.name is not None
    with session_scope(namespace.name) as tenant_session:
        if not invitation_routes._has_namespace_invitation_access(
            tenant_session, user.id, required_flag="w"
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invitation write permission required",
            )


@router.delete("/bulk", response_model=BulkDeleteResponse)
def bulk_cancel_invitations(
    body: BulkDeleteRequest,
    user: CurrentUser,
    db: invitation_routes.RootDB,
):
    """Bulk-remove invitations by id (pending or already-accepted).

    Mirrors `cancel_invitation`'s per-item authorization; partial failures are
    reported per id rather than aborting the whole batch.
    """
    deleted: list[str] = []
    errors: dict[str, str] = {}

    for raw_id in body.names:
        try:
            invitation_id = int(raw_id)
        except ValueError:
            errors[raw_id] = "Invalid invitation id"
            continue

        invitation = db.query(Invitation).filter_by(id=invitation_id).first()
        if not invitation:
            errors[raw_id] = "Not found"
            continue

        try:
            _authorize_invitation_removal(db, invitation, user)
        except HTTPException as e:
            errors[raw_id] = str(e.detail)
            continue

        try:
            db.delete(invitation)
            db.commit()
            deleted.append(raw_id)
        except Exception as e:
            db.rollback()
            logger.error(
                "invitations.failed_bulk_remove_invitation", invitation_id=invitation_id, error=e
            )
            errors[raw_id] = "Failed to remove invitation"

    return BulkDeleteResponse(deleted=deleted, errors=errors)


@router.delete("/{invitation_id}", response_model=MessageResponse)
def cancel_invitation(
    invitation_id: int,
    user: CurrentUser,
    db: invitation_routes.RootDB,
):
    """Remove an invitation (pending or already-accepted) for a namespace."""
    invitation = db.query(Invitation).filter_by(id=invitation_id).first()
    if not invitation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")

    _authorize_invitation_removal(db, invitation, user)

    try:
        db.delete(invitation)
        db.commit()
    except Exception as e:
        logger.error("invitations.failed_cancel_invitation", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to cancel invitation"
        ) from e

    return {"message": "Invitation canceled"}


@router.get("/pending", response_model=PendingInvitationsResponse)
def get_pending_invitations(
    user: CurrentUser,
    db: invitation_routes.RootDB,
):
    """Get pending invitations for the current user."""
    if is_community():
        # Invites are shared as links only; listing tokens by email would hand them out.
        return {"data": []}
    pending = (
        db.query(Invitation)
        .filter(
            or_(
                func.lower(Invitation.invited_name) == user.email.lower(),
                Invitation.invited_name == user.name,
            ),
            Invitation.used.is_(False),
        )
        .all()
    )

    data = serialize(pending, include=PendingInvitation.model_fields)
    return {"data": data}


@router.get(
    "/{namespace_name}",
    response_model=PaginatedResponse[InvitationListItem],
    response_model_exclude_none=True,  # no other nullable field in the envelope
)
def get_namespace_invitations(
    namespace_name: str,
    user: CurrentUser,
    db: invitation_routes.RootDB,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: str | None = Query(None),
    sort_by: str = Query("createdAt"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    """Get all invitations for a namespace, paginated/searched/sorted like other list endpoints."""
    namespace = db.query(Namespace).filter_by(name=namespace_name).first()
    if not namespace:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")

    current_user = db.query(User).filter_by(id=user.id).first()
    assert current_user is not None
    if namespace not in current_user.namespaces:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    with session_scope(namespace_name) as tenant_session:
        if not invitation_routes._has_namespace_invitation_access(
            tenant_session, user.id, required_flag="r"
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Invitation read permission required"
            )
        # Links are shown to managers only, and only while they still work.
        show_links = is_community() and invitation_routes._has_namespace_invitation_access(
            tenant_session, user.id, required_flag="w"
        )
    now = datetime.now(UTC)

    query = db.query(Invitation).filter_by(namespace_name=namespace_name)

    if search:
        query = query.filter(Invitation.invited_name.ilike(f"%{search}%"))

    total_count = query.count()

    query = apply_sort(query, Invitation, sort_by, order, allowed=InvitationListItem.model_fields)

    invitations = query.limit(page_size).offset((page - 1) * page_size).all()

    return {
        "data": [
            {
                "id": inv.id,
                "invited_name": inv.invited_name,
                "roles": inv.roles or [],
                "expires_at": inv.expires_at.isoformat(),
                "used": inv.used,
                "createdAt": inv.createdAt.isoformat(),
                "invite_url": community.invite_url(inv.token)
                if show_links and not inv.used and _aware(inv.expires_at) > now
                else None,
            }
            for inv in invitations
        ],
        "meta": {
            "total_count": total_count,
            "page": page,
            "page_size": page_size,
        },
    }
