"""Removing a user: leave every namespace (handing administration on where
needed), then delete the root ``User``. Shared by self-deletion and admin
deletion."""

from typing import cast

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from root.models.Invitation import Invitation
from root.services.namespace_governance import transfer_administration_if_needed
from shared.cache import NamespaceCache
from shared.database import ROOT_DB_NAME
from shared.database.locks import lock_key, try_advisory_lock
from shared.database.session import session_scope
from shared.email.service import send_namespace_administration_transferred_email
from shared.env import community_namespace, is_community
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.namespace_rbac import find_member, roles_write_holders
from shared.security.otp import invalidate_otp
from shared.security.user_sessions import community_admin_lock

logger = get_logger(__name__)
_OTP_PURPOSES = ("login", "password_change", "set_password", "email_change")


def detach_user_from_namespaces(
    namespaces: list[Namespace], username: str, user_id: int
) -> list[tuple[str, str]]:
    """Remove *username*'s tenant-side ``NamespaceUser`` row from each namespace,
    handing administration to another member first where the departure would
    otherwise strand the workspace.

    Root-side rows (``user_namespaces``, ``api_tokens``) are left to the caller's
    subsequent ``User`` delete, whose FK ``CASCADE`` removes them — so every
    caller MUST delete the user row after calling this.

    Returns ``(namespace, successor)`` pairs to notify once that delete commits.
    """
    transfers: list[tuple[str, str]] = []
    for namespace in namespaces:
        ns_name = cast("str", namespace.name)
        try:
            # Serialise against a concurrent departure from the same namespace so
            # two last administrators leaving at once cannot both see a spare.
            with try_advisory_lock(
                ROOT_DB_NAME, lock_key(f"namespace:membership:{ns_name}")
            ) as acquired:
                if acquired:
                    successor = transfer_administration_if_needed(namespace, username)
                    if successor:
                        transfers.append((ns_name, successor))
                else:
                    # Removal is never blocked on a lock. Skipping succession can
                    # strand the namespace, so this needs an operator's attention.
                    logger.error(
                        "namespace.succession_lock_unavailable",
                        namespace=ns_name,
                        departing=username,
                    )

                with session_scope(ns_name) as tenant_session:
                    ns_user = tenant_session.query(NamespaceUser).filter_by(user_id=user_id).first()
                    if ns_user:
                        tenant_session.delete(ns_user)
                        tenant_session.commit()
        except Exception as e:
            logger.warning(
                "users.failed_clean_namespaceuser_tenant_user",
                ns_name=ns_name,
                username=username,
                error=e,
            )
    return transfers


def finalize_namespace_departures(
    db: Session,
    namespace_names: list[str],
    transfers: list[tuple[str, str]],
    departing_username: str,
    *,
    reason: str,
    departed_email: str | None,
) -> None:
    """Post-``User``-delete cleanup: orphan any namespace left empty, and email
    whoever inherited administration. Best-effort — an unsent notice must not
    fail a deletion that is already done."""
    for ns_name in namespace_names:
        try:
            Namespace.orphan_if_empty(ns_name, reason=reason, departed_email=departed_email)
        except Exception as e:
            logger.warning("users.failed_check_namespace_orphaning", ns_name=ns_name, error=e)

    for ns_name, successor in transfers:
        try:
            successor_user = db.query(User).filter_by(name=successor).first()
            if not successor_user or not successor_user.email:
                logger.error(
                    "namespace.succession_email_unresolved",
                    namespace=ns_name,
                    successor=successor,
                )
                continue
            send_namespace_administration_transferred_email(
                to=successor_user.email,
                namespace=ns_name,
                previous_admin=departing_username,
            )
        except Exception as e:
            logger.error(
                "namespace.succession_email_failed",
                namespace=ns_name,
                successor=successor,
                error=str(e),
            )


def delete_own_account(db: Session, user, *, removed_by_admin: bool = False) -> None:
    """Delete *user*'s account: self-service (``DELETE /api/v1/users/me``) or a
    platform admin removal (``removed_by_admin``), where nobody is entitled to a
    restore link for namespaces left empty."""
    username = user.name
    namespaces = [ns for ns in user.namespaces if ns.name]
    namespace_names = [cast("str", ns.name) for ns in namespaces]

    # 1. Detach from every namespace: tenant NamespaceUser rows + admin
    #    succession. Root rows go with the User delete's CASCADE in step 3.
    #    (namespace, successor) pairs are notified after that commit.
    #    Community: the last-admin check and the tenant-row delete share one lock.
    with community_admin_lock():
        if is_community():
            with session_scope(community_namespace()) as tenant_session:
                member = find_member(tenant_session, user.id)  # by id: names can drift
                if member is None:
                    # Legacy row (user_id NULL, never backfilled): it grants nothing to
                    # whoever holds the name now, but it can still be the last roles:w
                    # holder, so it still blocks.
                    member = (
                        tenant_session.query(NamespaceUser)
                        .filter_by(user_id=None, name=username)
                        .first()
                    )
                if member is not None and roles_write_holders(tenant_session) == {member.name}:
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="last_admin")
        transfers = detach_user_from_namespaces(namespaces, username, user.id)

    # 2. Delete invitations addressed to this user (pending or used).
    try:
        # Addressed by username or by email (any case): a pending one must not let them back in.
        db.query(Invitation).filter(
            or_(
                Invitation.invited_name == username,
                func.lower(Invitation.invited_name) == (user.email or "").lower(),
            )
        ).delete(synchronize_session="fetch")
    except Exception as e:
        logger.warning("users.failed_delete_invitations_user", username=username, error=e)

    # 3. Delete the root User (user_namespaces rows are removed by FK CASCADE).
    root_user = db.query(User).filter_by(id=user.id).first()
    if not root_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    try:
        db.delete(root_user)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error("users.failed_delete_user", username=username, error=e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete account",
        ) from e

    # 3b. Orphan any namespace left empty, and email whoever inherited a
    #     workspace. After the commit above, so the removed associations are
    #     visible. Self-departure: the user's own address is a legitimate
    #     restore recipient.
    finalize_namespace_departures(
        db,
        namespace_names,
        transfers,
        username,
        reason="abandoned" if removed_by_admin else "left",
        departed_email=None if removed_by_admin else user.email,
    )

    # 4. Clean up any pending OTP keys in Redis (best-effort).
    for purpose in _OTP_PURPOSES:
        try:
            invalidate_otp(purpose, user.email)
        except Exception:
            logger.warning("users.otp_cleanup_failed", user=user.id, purpose=purpose, exc_info=True)

    NamespaceCache.invalidate_user(user.id)
    logger.info("users.account_deleted", user=username, id=user.id)
