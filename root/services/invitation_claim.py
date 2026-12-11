"""Claim an invitation: mark it used and add the user to its namespace."""

from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.orm import Session, joinedload

from root.models.Invitation import Invitation
from shared.cache import NamespaceCache
from shared.database.session import session_scope
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.delegation import ensure_can_assign, grantable_flags
from shared.security.namespace_rbac import drop_orphan_named, find_member

logger = get_logger(__name__)

# A NULL inviter is either a deleted account or an invitation sent before the column
# existed; the two cannot be told apart reliably, so one message covers both.
INVITER_REFUSAL = (
    "The person who sent this invitation is no longer a member, "
    "or it predates a security update; ask for a new invitation"
)


def drop_tenant_member(namespace_name: str, name: str, user_id: int | None) -> None:
    """Best effort: remove a tenant member whose root-side commit failed, so a
    retry with the same name is not blocked by an orphan row."""
    try:
        with session_scope(namespace_name) as tenant_session:
            tenant_session.query(NamespaceUser).filter_by(name=name, user_id=user_id).delete()
            tenant_session.commit()
    except Exception:  # noqa: BLE001 — cleanup must not mask the original failure
        logger.exception("invitation_claim.orphan_cleanup_failed", namespace=namespace_name)


def claim_invitation(db: Session, token: str, user: User) -> Invitation:
    """Validate and claim ``token`` for ``user``; commits ``db`` on success.

    Anything pending on ``db`` (e.g. a just-flushed new user) commits with the
    claim; on any failure ``db`` is rolled back and nothing is left behind.
    """
    invitation = (
        db.query(Invitation)
        .options(joinedload(Invitation.namespace))
        .filter_by(token=token)
        .first()
    )

    if not invitation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid invitation")

    if invitation.used:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invitation already used"
        )

    expires_at = invitation.expires_at
    if expires_at.tzinfo is None:  # SQLite drops the offset; stored values are UTC
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at < datetime.now(UTC):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invitation expired")

    if invitation.invited_name not in {user.name, user.email} and (
        invitation.invited_name.lower() != user.email.lower()
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Invitation not for this user"
        )

    namespace = invitation.namespace
    if not namespace or not namespace.name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid invitation namespace"
        )
    if namespace.orphaned_at is not None:
        # The namespace lost its last member and is closing. Accepting would
        # re-adopt it out from under the closure — the sanctioned way back is
        # the restore link mailed to its owner.
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This namespace has been closed and is pending deletion",
        )

    current_user = db.query(User).filter_by(id=user.id).first()
    assert current_user is not None

    if namespace in current_user.namespaces:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Already member of namespace"
        )

    # Claim the invitation atomically: of two concurrent accepts, the second
    # UPDATE waits on the row lock and then matches nothing. Held until commit.
    claimed = (
        db.query(Invitation)
        .filter(Invitation.id == invitation.id, Invitation.used.is_(False))
        .update({"used": True, "used_at": datetime.now(UTC)}, synchronize_session=False)
    )
    if not claimed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invitation already used"
        )

    tenant_row_added = False
    try:
        # Add user to namespace in root DB
        current_user.namespaces.append(namespace)

        # Create NamespaceUser in tenant DB
        with session_scope(namespace.name) as tenant_session:
            roles = []
            for role_name in invitation.roles:
                role = tenant_session.query(Role).filter_by(name=role_name).first()
                if role:
                    roles.append(role)

            # The inviter's rights may have shrunk, or a role grown, since the
            # invite: accepting assigns the roles now, so check them now.
            # A NULL inviter (account deleted) is refused too, never waved through.
            inviter = (
                find_member(tenant_session, invitation.invited_by_id)
                if invitation.invited_by_id is not None
                else None
            )
            if inviter is None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=INVITER_REFUSAL,
                )
            ensure_can_assign(roles, grantable_flags(inviter.roles))

            drop_orphan_named(tenant_session, user.name)
            nsp_user = NamespaceUser(name=user.name, user_id=user.id, roles=roles)
            tenant_session.add(nsp_user)
            tenant_session.commit()
        tenant_row_added = True

        db.commit()
        tenant_row_added = False

        # Membership changed: drop this user's cached namespace list.
        NamespaceCache.invalidate_user(user.id)
    except HTTPException:
        db.rollback()  # releases the claim: the invitation stays unused
        raise
    except Exception as e:
        db.rollback()
        if tenant_row_added:
            drop_tenant_member(namespace.name, user.name, user.id)
        logger.error("invitations.failed_accept_invitation", error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to accept invitation",
        ) from e

    return invitation
