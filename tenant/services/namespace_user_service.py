"""Namespace user write operations used by ``tenant/routes/v1/users_mutations.py``.

Every change is guarded so the namespace always keeps at least one user with
``roles:w`` — losing the last one would lock role management out for good.
Removing a user also revokes their root-side access (association, API tokens, cache).
"""

from contextlib import nullcontext

from fastapi import HTTPException, status
from sqlalchemy.orm import Session, joinedload

from shared.env import is_community
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.SSOConnection import SSOConnection
from shared.observability.logging import get_logger
from shared.security.delegation import ensure_can_assign
from shared.security.internal_client import internal_call
from shared.security.namespace_rbac import grants_roles_write, roles_write_holders
from shared.security.user_sessions import community_admin_lock
from tenant.services import audit

logger = get_logger(__name__)


def _revoke_root_access(username: str, namespace: str) -> None:
    # Best effort: the tenant row is already gone; a failure here is logged, not raised.
    try:
        Namespace.remove_user(username, namespace)
    except Exception:
        logger.exception("namespace_user_service.revoke_root_access_failed", user=username)


def _last_holder_message(name: str) -> str:
    return (
        f"Cannot remove '{name}' — they are the last user with "
        "role-management access (roles:w). Grant roles:w to another user first."
    )


def _delete_member_account(db: Session, nsp_user: NamespaceUser, requester_id: int | None) -> None:
    """Community: leaving the one namespace leaves the instance, so the account is
    deleted by root's account-deletion service (it also removes the tenant row and
    takes the last-admin lock). Not best-effort: a failure keeps the member and a
    retry is safe.

    Audited here first (root has no tenant audit listener), and root records its own
    entry with the actor id we pass. Only root's own "user_not_found" answer counts as
    "already gone": any other 404 is a wrong ROOT_API_URL or a root without the route.
    """
    if not is_community():
        return
    audit.record(db, "delete", "members", nsp_user.name or "", "account deleted")
    db.commit()
    if nsp_user.user_id is None:
        return
    query = f"?actor_id={requester_id}" if requester_id is not None else ""
    code, body = internal_call(
        "DELETE",
        "ROOT_API_URL",
        f"/internal/v1/community/users/{nsp_user.user_id}{query}",
        timeout=30,
    )
    if code == status.HTTP_200_OK:
        return
    if code == status.HTTP_404_NOT_FOUND and (body or {}).get("error") == "user_not_found":
        return
    if code == status.HTTP_409_CONFLICT:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED, detail=_last_holder_message(nsp_user.name or "")
        )
    logger.error("namespace_user_service.root_deletion_failed", status=code)
    raise HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY, detail="The account service did not answer"
    )


def _delete_member_row(db: Session, nsp_user: NamespaceUser) -> None:
    row: NamespaceUser | None = nsp_user
    if is_community():
        name, user_id = nsp_user.name, nsp_user.user_id
        db.expire_all()  # root's deletion removed the row through its own session
        query = db.query(NamespaceUser)
        # By id when there is one: a same-named newcomer must not be removed instead.
        row = (
            query.filter_by(user_id=user_id).first()
            if user_id is not None
            else query.filter_by(name=name, user_id=None).first()
        )
        if row is None:
            return
    db.delete(row)
    db.commit()


def _removal_lock(namespace: str):
    """Community: root takes its own lock per account. Cloud: the namespace's lock, shared
    with role changes and SCIM, so two removals or a removal and a deprovision can't both
    pass the last-administrator check."""
    return nullcontext() if is_community() else community_admin_lock(namespace)


def _ensure_may_remove(nsp_user: NamespaceUser, grantable: dict[str, str] | None) -> None:
    """Community removal deletes the account: same delegation rule as a reset link."""
    if is_community() and grantable is not None:
        ensure_can_assign(nsp_user.roles or [], grantable)


def _ensure_roles_not_sso_managed(db: Session) -> None:
    sso_conn = db.query(SSOConnection).filter_by(enabled=True).first()
    if sso_conn and sso_conn.is_role_mapping_enabled:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail=(
                "Role management is disabled: this namespace has an active SSO "
                "connection with role mapping. Roles are managed by your identity "
                "provider (Keycloak). Use the Sync button in Workspace → SSO to "
                "update user roles."
            ),
        )


def update_user_roles(
    db: Session, name: str, roles: str, *, grantable: dict[str, str], namespace: str | None = None
) -> NamespaceUser:
    with community_admin_lock(namespace):
        return _update_user_roles(db, name, roles, grantable=grantable)


def _update_user_roles(
    db: Session, name: str, roles: str, *, grantable: dict[str, str]
) -> NamespaceUser:
    """Replace a user's roles with the comma-separated ``roles`` (empty = no change).

    Only roles the caller could have granted themselves may be added
    (shared/security/delegation.py); removing a role is always allowed.
    """
    user = db.query(NamespaceUser).filter_by(name=name).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if roles:
        _ensure_roles_not_sso_managed(db)
        new_names = set(roles.split(","))
        current_names = {role.name for role in user.roles}
        to_remove = current_names - new_names

        added: list[Role] = []
        for role_name in new_names - current_names:
            role = db.query(Role).filter_by(name=role_name).first()
            if not role:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail=f"Role {role_name} does not exist"
                )
            added.append(role)
        ensure_can_assign(added, grantable)

        if to_remove:
            holders = roles_write_holders(db)
            kept = [r for r in user.roles if r.name not in to_remove]
            if user.name in holders and len(holders) <= 1 and not grants_roles_write(kept + added):
                raise HTTPException(
                    status_code=status.HTTP_423_LOCKED,
                    detail=(
                        f"Cannot remove role-management access (roles:w) from "
                        f"'{user.name}' — they are the last user who has it. "
                        "Grant roles:w to another user first."
                    ),
                )

        user.roles = [r for r in user.roles if r.name not in to_remove] + added

    try:
        db.merge(user)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("namespace_user_service.update_failed", user=name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to update user"
        ) from exc
    return user


def remove_users(db: Session, names: list[str], **kwargs) -> tuple[list[str], dict[str, str]]:
    with _removal_lock(kwargs["namespace"]):
        return _remove_users(db, names, **kwargs)


def _remove_users(
    db: Session,
    names: list[str],
    *,
    namespace: str,
    requester: str | None,
    requester_id: int | None = None,
    grantable: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, str]]:
    # Community: no lock here, each account deletion takes it in root, one member at a
    # time, so a bulk removal never holds it across the loop.
    deleted: list[str] = []
    errors: dict[str, str] = {}
    remaining_holders = roles_write_holders(db)
    for name in names:
        if name == requester:
            errors[name] = "Cannot remove yourself"
            continue
        nsp_user = db.query(NamespaceUser).filter_by(name=name).first()
        if nsp_user is None:
            errors[name] = "Not found"
            continue
        if name in remaining_holders and len(remaining_holders) <= 1:
            errors[name] = "Cannot remove the last user with role-management access (roles:w)"
            continue
        try:
            _ensure_may_remove(nsp_user, grantable)
            _delete_member_account(db, nsp_user, requester_id)
            _delete_member_row(db, nsp_user)
        except HTTPException as exc:  # refused: delegation, last administrator, root down
            db.rollback()
            errors[name] = (
                "Cannot remove the last user with role-management access (roles:w)"
                if exc.status_code == status.HTTP_423_LOCKED
                else str(exc.detail)
            )
            logger.info(
                "namespace_user_service.bulk_remove_refused", user=name, status=exc.status_code
            )
            continue
        except Exception:
            db.rollback()
            logger.exception("namespace_user_service.bulk_remove_failed", user=name)
            errors[name] = "Remove failed"
            continue
        deleted.append(name)
        remaining_holders.discard(name)
        _revoke_root_access(name, namespace)
    return deleted, errors


def remove_user(db: Session, name: str, **kwargs) -> None:
    with _removal_lock(kwargs["namespace"]):
        _remove_user(db, name, **kwargs)


def _remove_user(
    db: Session,
    name: str,
    *,
    namespace: str,
    requester: str | None,
    requester_id: int | None = None,
    grantable: dict[str, str] | None = None,
) -> None:
    nsp_user = (
        db.query(NamespaceUser)
        .options(joinedload(NamespaceUser.roles))
        .filter_by(name=name)
        .first()
    )
    if not nsp_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if nsp_user.name == requester:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot remove yourself"
        )

    _ensure_may_remove(nsp_user, grantable)
    holders = roles_write_holders(db)
    if nsp_user.name in holders and len(holders) <= 1:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED, detail=_last_holder_message(nsp_user.name)
        )

    try:
        _delete_member_account(db, nsp_user, requester_id)
        _delete_member_row(db, nsp_user)
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("namespace_user_service.remove_failed", user=name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to remove user"
        ) from exc
    _revoke_root_access(name, namespace)


def remove_all_users(db: Session, *, namespace: str) -> None:
    users = db.query(NamespaceUser).all()
    if not users:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No user found in database"
        )
    if roles_write_holders(db):
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail=(
                "Cannot delete all users while any user still holds role-management "
                "access (roles:w) — this would leave the namespace with no way to "
                "manage roles again."
            ),
        )

    deleted_usernames: list[str] = []
    for user in users:
        try:
            if user.name:
                deleted_usernames.append(user.name)
            db.delete(user)
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.exception("namespace_user_service.remove_failed", user=user.name)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to delete user {user.name}",
            ) from exc
    for username in deleted_usernames:
        _revoke_root_access(username, namespace)
