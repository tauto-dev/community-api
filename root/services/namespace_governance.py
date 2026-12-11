"""Keeping every namespace administrable across the two self-departure paths.

A namespace with more than one member must always retain at least one member
holding ``roles:w``. The tenant API already enforces that floor when one user
removes another; these are the root-side equivalents, for the two paths where a
user removes *themselves*: ``POST /namespaces/{name}/leave`` and
``DELETE /users/me``.

The invariant is the same on both paths; the mechanism differs, because blocking
is only legitimate when the remedy is cheap and the actor sticks around to apply
it:

- **Leaving** is voluntary and reversible, the member is looking at the page, and
  the fix is two clicks — so it is refused with 423 and the refusal names the
  remedy.
- **Deleting your account** is a right, it is irreversible, and its only
  "remedy" would be to delete the workspaces you solely administer, which
  destroys other members' data to let you exercise your own right. So it is
  never blocked; administration transfers to another member instead.

Sole-member departures are exempt from both: the namespace orphans, billing
closes with a final invoice, and a restore link is emailed. That is the correct
outcome and is left alone.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from shared.database import DatabaseManager
from shared.database.session import session_scope
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.observability.logging import get_logger
from shared.security.namespace_rbac import find_member, roles_write_holders
from shared.security.permissions import has_required_permission

logger = get_logger(__name__)

# The built-in role granted to a successor. Safe to select by name even though
# the invariant is flag-based: PROTECTED_ROLE_FLOORS in tenant/services/role_service.py
# pins "admin" to roles:rw and is_protected_role_name blocks deleting it, so in
# any namespace created since those guards landed this role exists and grants
# roles:w. Older namespaces may lack it — hence the best-effort handling below.
_ADMIN_ROLE_NAME = "admin"


@dataclass(frozen=True)
class DepartureState:
    """What would happen if a given member left, and why.

    Returned to the UI so the Leave control can explain itself before it is
    pressed, and consumed by the guard below so the answer the page renders and
    the answer the API enforces come from one computation.
    """

    member_count: int
    #: ``None`` when the tenant database is gone and roles cannot be consulted.
    administrator_count: int | None
    blocked: bool
    reason: str | None


def describe_departure(namespace: Namespace, username: str) -> DepartureState:
    """Work out whether *username* may leave *namespace*, and what it would cost.

    A departure is blocked only when it would strand the namespace with nobody
    holding ``roles:w``. Three cases are deliberately *not* lockouts:

    - **Sole member.** The orphan/restore path owns this; blocking would make a
      one-person workspace impossible to leave. Membership is counted from the
      root DB, the source of truth for it, consistent with ``orphan_if_empty``.
    - **Tenant database is gone.** A namespace row that outlived its database has
      no roles to consult; refusing would make the stale row un-leavable.
      Mirrors the same guard in ``delete_namespace``.
    - **Nobody holds roles:w already.** Departing cannot remove what is not
      there, and refusing would trap members in an already-broken namespace.
    """
    if namespace.name is None:
        raise ValueError("namespace name is required")

    member_count = len(namespace.users)

    if not DatabaseManager.database_exists(namespace.name):
        return DepartureState(member_count, None, blocked=False, reason=None)

    with session_scope(namespace.name) as tenant_session:
        holders = roles_write_holders(tenant_session)

    blocked = member_count > 1 and username in holders and len(holders) <= 1
    return DepartureState(
        member_count=member_count,
        administrator_count=len(holders),
        blocked=blocked,
        reason=_last_administrator_reason(namespace.name) if blocked else None,
    )


def _last_administrator_reason(namespace_name: str) -> str:
    """The refusal, as the member reading it needs to act on it.

    One definition, used both as the 423 detail and as the tooltip on a
    pre-disabled Leave button, so the page and the API never explain the same
    state two different ways. The root API's exception handler reshapes
    ``detail`` into ``{error, message}`` and the frontend's
    ``notifyActionResult`` prefers ``result.error``, so this lands in the toast
    verbatim — hence a full sentence that names the remedy.
    """
    return (
        f"Cannot leave '{namespace_name}' — you are the last member with "
        "role-management access (roles:w). Grant roles:w to another member "
        "first, or delete the workspace."
    )


def assert_departure_keeps_an_administrator(namespace: Namespace, username: str) -> None:
    """Refuse a *voluntary* departure that would strand the namespace.

    Raises 423 LOCKED, matching the tenant API's removal guards. 423 rather than
    403 because the caller is not forbidden — the workspace is locked into
    keeping them only until they hand role management to someone else.
    """
    state = describe_departure(namespace, username)
    if state.blocked:
        raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=state.reason)


def _pick_successor(
    tenant_session, namespace: Namespace, departing_username: str
) -> NamespaceUser | None:
    """Choose who inherits administration of *namespace*.

    The namespace creator when they are still a member, otherwise the
    lowest-``id`` remaining member. Deterministic so the outcome is explainable
    to whoever it lands on.

    *departing_username* is excluded from both branches. They are still a member
    at this point — deliberately, so the holder count matches the leave path —
    and the creator deleting their own account is exactly the case that would
    otherwise "transfer" administration to the person being deleted and leave
    the namespace stranded anyway.

    ``NamespaceUser`` carries no join timestamp, so lowest ``id`` is an
    insertion-order proxy rather than a true "earliest joined": an SSO sync that
    recreates a row moves that member to the back of the queue. Acceptable for a
    tie-break nobody can predict a better answer for.
    """
    candidates = (
        tenant_session.query(NamespaceUser)
        .filter(NamespaceUser.name != departing_username)
        .order_by(NamespaceUser.id)
        .all()
    )
    if not candidates:
        return None

    creator_id = namespace.created_by_id
    if creator_id is not None:
        for candidate in candidates:
            if candidate.user_id == creator_id:
                return candidate

    return candidates[0]


def transfer_administration_if_needed(namespace: Namespace, departing_username: str) -> str | None:
    """Hand administration to another member when *departing_username* is the last.

    Used by account deletion, which is never blocked. Returns the successor's
    username so the caller can notify them, or ``None`` when no transfer was
    needed or none was possible.

    Best-effort by contract: an account deletion is irreversible and must never
    be unwound over a role insert. Every failure here is logged and swallowed —
    loudly, because the outcome is a namespace that needs an operator.
    """
    if not describe_departure(namespace, departing_username).blocked:
        return None

    if namespace.name is None:
        raise ValueError("namespace name is required")

    try:
        with session_scope(namespace.name) as tenant_session:
            successor = _pick_successor(tenant_session, namespace, departing_username)
            if not successor:
                logger.error(
                    "namespace.succession_no_candidate",
                    namespace=namespace.name,
                    departing=departing_username,
                )
                return None

            admin_role = tenant_session.query(Role).filter_by(name=_ADMIN_ROLE_NAME).first()
            if not admin_role:
                logger.error(
                    "namespace.succession_no_admin_role",
                    namespace=namespace.name,
                    departing=departing_username,
                    successor=successor.name,
                )
                return None

            if admin_role not in successor.roles:
                successor.roles.append(admin_role)
                tenant_session.commit()

            logger.info(
                "namespace.administration_transferred",
                namespace=namespace.name,
                departing=departing_username,
                successor=successor.name,
            )
            return successor.name

    except Exception as exc:
        logger.error(
            "namespace.succession_failed",
            namespace=namespace.name,
            departing=departing_username,
            error=str(exc),
        )
        return None


def can_manage_namespace(tenant_session: Session, user_id: int, required_flag: str = "d") -> bool:
    """
    Return True when the user can manage namespace-level root operations.

    Requires explicit ``namespace`` endpoint permission on any role.
    """
    nsp_user = find_member(tenant_session, user_id)
    if not nsp_user:
        return False

    for role in nsp_user.roles or []:
        endpoints = role.endpoints or {}
        if has_required_permission(endpoints.get("namespace"), required_flag):
            return True

    return False
