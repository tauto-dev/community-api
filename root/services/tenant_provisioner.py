"""Tenant Provisioner Service.

Creates tenant databases through the tenant API, then seeds their initial
admin. Root ships no tenant code: the tenant schema and its migrations belong to
the tenant API (POST /internal/v1/tenant/provision, tenant/routes/internal.py).
"""

from __future__ import annotations

from root.defaults import ADMIN_ROLE, USER_ROLE
from shared.database.session import session_scope
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.observability.logging import get_logger
from shared.security.internal_client import internal_call
from shared.security.namespace_rbac import drop_orphan_named

logger = get_logger(__name__)

# Creating a database and running every tenant migration takes seconds; a
# minute leaves room for a slow Postgres.
_PROVISION_TIMEOUT_S = 60.0


class NamespaceTaken(Exception):
    """The tenant API found a database with this name already."""


class TenantProvisioner:
    """Provision new tenant databases and seed default roles + initial admin user."""

    def provision_tenant(self, tenant_name: str) -> None:
        """Have the tenant API create the database and run all tenant migrations.

        Raises NamespaceTaken if the database already exists (it is never
        touched), RuntimeError otherwise. A failed migration is cleaned up by the
        tenant API. With no answer at all, the database may or may not exist:
        root leaves it alone, since it could be a concurrent creation's.
        """
        status, _ = internal_call(
            "POST",
            "TENANT_API_URL",
            f"/internal/v1/tenant/provision/{tenant_name}",
            timeout=_PROVISION_TIMEOUT_S,
        )
        if status == 201:
            return
        if status == 409:
            raise NamespaceTaken(tenant_name)
        raise RuntimeError(
            f"tenant provisioning failed (HTTP {status})"
            if status
            else "tenant provisioning got no answer (TENANT_API_URL unset or unreachable)"
        )

    def create_initial_admin(
        self, tenant_name: str, admin_username: str, admin_user_id: int
    ) -> None:
        """
        Create the initial admin user in a new tenant database.
        Also creates default roles.

        Idempotent: a namespace restore re-seeds admin access into a tenant DB
        whose ``roles``/``namespace_users`` rows may already exist (deletion
        only removes the last member's ``NamespaceUser`` row, never the
        ``Role`` rows — see ``Namespace.remove_user``). Re-running this must
        get-or-create rather than blind-insert, or the unique ``Role.name``
        constraint rolls the whole seed back.
        """
        with session_scope(tenant_name) as session:
            admin_role = session.query(Role).filter_by(name=ADMIN_ROLE["name"]).first()
            if admin_role is None:
                admin_role = Role(
                    name=ADMIN_ROLE["name"],
                    description=ADMIN_ROLE["description"],
                    endpoints=ADMIN_ROLE["endpoints"],
                    createdBy="system",
                )
                session.add(admin_role)

            user_role = session.query(Role).filter_by(name=USER_ROLE["name"]).first()
            if user_role is None:
                user_role = Role(
                    name=USER_ROLE["name"],
                    description=USER_ROLE["description"],
                    endpoints=USER_ROLE["endpoints"],
                    createdBy="system",
                )
                session.add(user_role)
            session.flush()

            admin_user = session.query(NamespaceUser).filter_by(user_id=admin_user_id).first()
            if admin_user is None:
                drop_orphan_named(session, admin_username)
                admin_user = NamespaceUser(
                    name=admin_username, user_id=admin_user_id, roles=[admin_role]
                )
                session.add(admin_user)
            elif admin_role not in admin_user.roles:
                admin_user.roles.append(admin_role)

            session.commit()
