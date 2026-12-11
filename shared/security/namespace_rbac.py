"""Namespace role resolution shared by the Tenant and Billing APIs.

Lives here rather than in ``tenant/`` because the Billing API needs the exact
same role lookup but must not import the tenant package — it is a separate
service with its own database and deliberately shares no application code with
the tenant app.

Nothing here is new machinery: the models (:mod:`shared.models`), the
per-namespace session helper (:func:`shared.database.session.get_db_session`)
and the flag check (:func:`shared.security.permissions.has_required_permission`)
were already shared. Only the handful of lines that glue them together were
stranded in ``tenant/utils/auth_context.py``.

The tenant API layers path-derived resource resolution, SSO enforcement and
API-token auth on top of these primitives; billing passes its resource and flag
explicitly. Both end up asking the same question of the same data.
"""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import HTTPException, status
from sqlalchemy.orm import Session, joinedload

from shared.database import DatabaseManager
from shared.database.session import get_db_session
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User
from shared.security.permissions import has_required_permission
from shared.security.sso_verification import is_sso_enforced, is_sso_verified


def find_member(
    session: Session, user_id: int | None, *, active_only: bool = False
) -> NamespaceUser | None:
    """The tenant member for root account *user_id* (with roles), by id only.

    Never by name: a username can change hands, and a fallback to it would hand
    a former member's roles to whoever takes their name next.
    """
    if user_id is None:
        return None
    query = (
        session.query(NamespaceUser)
        .options(joinedload(NamespaceUser.roles))
        .filter_by(user_id=user_id)
    )
    if active_only:
        query = query.filter_by(is_active=True)
    return query.first()


def drop_orphan_named(session: Session, name: str | None) -> None:
    """Remove a member row called *name* that belongs to no account.

    Such rows (``user_id`` NULL: their account was gone when ids were
    backfilled) grant nothing, but the unique name would stop a new member
    who now holds that username from joining. Call before inserting a member.
    """
    if name:
        session.query(NamespaceUser).filter(
            NamespaceUser.name == name, NamespaceUser.user_id.is_(None)
        ).delete(synchronize_session=False)


def has_resource_permission(nsp_user: NamespaceUser, resource: str, flag: str) -> bool:
    """True when any of *nsp_user*'s roles grants *flag* on *resource*.

    Routed through :func:`has_required_permission` rather than a substring test
    against the raw endpoints value, so roles that store action arrays
    (``["read", "write"]``) resolve the same as roles storing flag strings
    (``"rw"``). Both forms are accepted by ``normalize_role_endpoints``, so both
    can reach the database.
    """
    return any(
        has_required_permission((role.endpoints or {}).get(resource), flag)
        for role in nsp_user.roles
    )


def require_namespace_membership(user: User, namespace: str | None) -> None:
    """Ensure a namespace was provided and that *user* belongs to it.

    404 rather than 403 for a non-member, so the response cannot be used to
    probe which namespaces exist.
    """
    if not namespace:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Namespace not found in request",
        )
    if namespace not in [ns.name for ns in user.namespaces]:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Namespace not found or access denied",
        )


def resolve_namespace_member(
    user: User,
    namespace: str,
    *,
    enforce_sso: bool = True,
) -> NamespaceUser | None:
    """SSO enforcement and role loading against a single tenant session.

    The SSO gate and the role load each used to run their own
    ``database_exists`` probe and open their own tenant session, so every
    authenticated request paid two admin-pool queries and checked out two tenant
    connections before the handler's own session made a third — against a pool of
    ``DB_POOL_SIZE`` + ``DB_MAX_OVERFLOW`` per namespace per replica. Both
    questions are asked of the same database at the same moment, so they share
    one probe and one session here.

    Ordering is load-bearing and unchanged: SSO is enforced *before* roles are
    read, so a user who has not completed SSO never has their permissions
    evaluated. Membership is checked by the caller, before either.

    A namespace whose database is gone (mid-purge, or a root row that outlived
    its database) has no members and no ``sso_connections`` row, so it returns
    ``None`` and the caller denies access the same way it denies an unknown user.
    """
    if not DatabaseManager.database_exists(namespace):
        return None

    nsp_user = None
    for db_session in get_db_session(namespace):
        if enforce_sso and is_sso_enforced(db_session) and not is_sso_verified(user.id, namespace):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="SSO authentication required",
                headers={"X-SSO-Required": namespace},
            )

        nsp_user = find_member(db_session, user.id, active_only=True)
        break
    return nsp_user


def authorize_namespace(
    user: User,
    namespace: str,
    resources: Sequence[str],
    flag: str,
    *,
    enforce_sso: bool = True,
) -> NamespaceUser:
    """The full namespace authorization chain, shared by the Tenant and Billing APIs.

    Membership → SSO → roles → permission flag, in that order: a non-member must
    not learn the namespace exists, and a user who has not completed SSO must not
    have their roles evaluated.

    *resources* is a sequence because the tenant API derives several candidate
    blueprints from a request path (``/versions/plays`` authorizes against
    ``plays``); billing passes a single explicit resource. Access is granted if
    any candidate carries *flag*.

    *enforce_sso* exists for the one documented exception: the tenant SSO admin
    routes themselves, which must stay reachable so an admin can never lock
    themselves out of the very screens that fix SSO.
    """
    require_namespace_membership(user, namespace)

    nsp_user = resolve_namespace_member(user, namespace, enforce_sso=enforce_sso)
    if not nsp_user or not nsp_user.roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User not found in namespace or has no roles",
        )

    if not any(has_resource_permission(nsp_user, resource, flag) for resource in resources):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission denied",
        )
    return nsp_user


def grants_roles_write(roles: Sequence[Role]) -> bool:
    """True when any role in *roles* grants ``roles:w``.

    Same predicate as :func:`has_resource_permission`, over a bare role list
    rather than a loaded ``NamespaceUser`` — the callers that need it are
    reasoning about a role set they are about to assign, before any user holds
    it.
    """
    return any(has_required_permission((role.endpoints or {}).get("roles"), "w") for role in roles)


def roles_write_holders(session) -> set[str]:
    """Names of namespace users who currently hold ``roles:w`` via any role.

    The floor that keeps a namespace administrable: every guard that removes a
    user, strips a role, or lets a member depart checks that it is not emptying
    this set. Shared by the tenant API's removal guards and the root API's
    departure guards so there is exactly one definition of "administrator".

    *session* is a session against the namespace's **tenant** database.
    """
    users = session.query(NamespaceUser).options(joinedload(NamespaceUser.roles)).all()
    return {u.name for u in users if u.name and u.is_active and grants_roles_write(u.roles)}
