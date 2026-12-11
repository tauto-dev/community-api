from contextlib import contextmanager

import pytest

import root.services.tenant_provisioner as tenant_provisioner
from root.defaults import ADMIN_ROLE, USER_ROLE
from root.services.tenant_provisioner import TenantProvisioner
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role

pytestmark = pytest.mark.unit


@contextmanager
def _session_ctx(session):
    yield session


def test_create_initial_admin_seeds_roles_and_admin_user(tenant_db, mocker):
    mocker.patch.object(tenant_provisioner, "session_scope", return_value=_session_ctx(tenant_db))

    TenantProvisioner().create_initial_admin("workspace1", "alice", 1)

    roles = {r.name for r in tenant_db.query(Role).all()}
    assert roles == {ADMIN_ROLE["name"], USER_ROLE["name"]}

    admin_user = tenant_db.query(NamespaceUser).filter_by(name="alice").one()
    assert [r.name for r in admin_user.roles] == [ADMIN_ROLE["name"]]


def test_create_initial_admin_is_idempotent_after_namespace_restore(tenant_db, mocker):
    """Regression test: a namespace restore re-seeds admin access into a tenant
    DB whose ``Role`` rows already exist — namespace deletion only removes the
    last member's ``NamespaceUser`` row, never the ``Role`` rows. A blind
    insert of the default roles used to violate the unique ``Role.name``
    constraint, roll back the whole seed, and leave the restored user with no
    ``NamespaceUser``/admin role at all.
    """
    mocker.patch.object(
        tenant_provisioner, "session_scope", side_effect=lambda _name: _session_ctx(tenant_db)
    )

    # First seed, as namespace creation does.
    TenantProvisioner().create_initial_admin("workspace1", "alice", 1)
    # Alice later leaves, deleting her NamespaceUser row but leaving the roles.
    tenant_db.query(NamespaceUser).filter_by(name="alice").delete()
    tenant_db.commit()
    assert tenant_db.query(Role).count() == 2

    # Restore re-seeds admin access for the returning user.
    TenantProvisioner().create_initial_admin("workspace1", "alice", 1)

    assert tenant_db.query(Role).count() == 2
    admin_user = tenant_db.query(NamespaceUser).filter_by(name="alice").one()
    assert [r.name for r in admin_user.roles] == [ADMIN_ROLE["name"]]


def test_create_initial_admin_grants_admin_role_to_existing_user_missing_it(tenant_db, mocker):
    mocker.patch.object(tenant_provisioner, "session_scope", return_value=_session_ctx(tenant_db))

    user_role = Role(
        name=USER_ROLE["name"],
        description=USER_ROLE["description"],
        endpoints=USER_ROLE["endpoints"],
        createdBy="system",
    )
    tenant_db.add(user_role)
    tenant_db.flush()
    tenant_db.add(NamespaceUser(name="alice", user_id=1, roles=[user_role]))
    tenant_db.commit()

    TenantProvisioner().create_initial_admin("workspace1", "alice", 1)

    admin_user = tenant_db.query(NamespaceUser).filter_by(name="alice").one()
    assert {r.name for r in admin_user.roles} == {ADMIN_ROLE["name"], USER_ROLE["name"]}
