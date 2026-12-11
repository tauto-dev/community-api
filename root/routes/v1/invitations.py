"""Inviting someone to a namespace and accepting an invitation, plus the access
check the other invitation routes share."""

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Form, HTTPException, status
from sqlalchemy.orm import Session

from root.dependencies import RootDB
from root.models.Invitation import Invitation
from root.schemas.invitations import InvitationAcceptedResponse, InvitationCreatedResponse
from root.services import community
from root.services.invitation_claim import claim_invitation
from shared.database.session import session_scope
from shared.env import is_community
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.auth import CurrentUser
from shared.security.delegation import ensure_can_assign, grantable_flags
from shared.security.namespace_rbac import find_member
from shared.security.permissions import has_required_permission

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/invitations", tags=["invitations"])


# Dependencies


def _load_member(tenant_session: Session, user_id: int) -> NamespaceUser | None:
    return find_member(tenant_session, user_id)


def _has_namespace_invitation_access(
    tenant_session: Session, user_id: int, required_flag: str
) -> bool:
    """
    Check whether a namespace user can manage invitations in a namespace.

    Invitation governance maps to namespace user management rights.
    """
    nsp_user = _load_member(tenant_session, user_id)
    if not nsp_user:
        return False

    for role in nsp_user.roles or []:
        endpoints = role.endpoints or {}

        if has_required_permission(endpoints.get("namespace_users"), required_flag):
            return True

        invitations_permission = endpoints.get("invitations")
        if invitations_permission and has_required_permission(
            invitations_permission, required_flag
        ):
            return True

    return False


@router.post(
    "",
    response_model=InvitationCreatedResponse,
    response_model_exclude_none=True,  # cloud bodies keep no invite_url key
    status_code=status.HTTP_201_CREATED,
)
def create_invitation(
    user: CurrentUser,
    db: RootDB,
    namespace: str = Form(..., alias="namespace"),
    invited_name: str = Form(...),
    roles: list[str] = Form(default=[]),
    # Bounded: a negative value made an invite born expired, a huge one overflowed.
    expires_hours: int = Form(default=48, ge=1, le=720),
):
    """Create an invitation to a namespace."""
    if not namespace or not invited_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Missing required fields"
        )

    # Verify namespace exists and user has access
    ns = db.query(Namespace).filter_by(name=namespace).first()
    if not ns:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Namespace not found")

    current_user = db.query(User).filter_by(id=user.id).first()
    assert current_user is not None
    if ns not in current_user.namespaces:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    with session_scope(namespace) as tenant_session:
        if not _has_namespace_invitation_access(tenant_session, user.id, required_flag="w"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Invitation write permission required"
            )
        # Inviting with a role is assigning it: no more than the inviter holds.
        wanted = tenant_session.query(Role).filter(Role.name.in_(roles)).all()
        unknown = sorted(set(roles) - {role.name for role in wanted})
        if unknown:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown role(s): {', '.join(unknown)}",
            )
        inviter = _load_member(tenant_session, user.id)
        ensure_can_assign(wanted, grantable_flags(inviter.roles if inviter else []))

    invited_name = invited_name.strip()
    if "@" in invited_name:  # emails are matched lowercase (register lowercases)
        invited_name = invited_name.lower()
    if not invited_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Missing required fields"
        )

    # Generate token
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + timedelta(hours=expires_hours)

    invitation = Invitation(
        token=token,
        invited_name=invited_name,
        namespace_name=namespace,
        expires_at=expires_at,
        roles=roles,
        invited_by_id=user.id,
    )

    try:
        db.add(invitation)
        db.commit()
    except Exception as e:
        logger.error("invitations.failed_create_invitation", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create invitation",
        ) from e

    return {
        "message": "Invitation created",
        "token": token,
        "expires_at": expires_at.isoformat(),
        "invite_url": community.invite_url(token) if is_community() else None,
    }


@router.post("/accept", response_model=InvitationAcceptedResponse)
def accept_invitation(
    user: CurrentUser,
    db: RootDB,
    token: str = Form(...),
):
    """Accept an invitation to join a namespace."""
    if not token:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Token required")

    invitation = claim_invitation(db, token, user)
    return {"message": "Invitation accepted", "namespace": invitation.namespace.name}
