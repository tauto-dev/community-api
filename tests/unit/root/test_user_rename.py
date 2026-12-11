"""A freed username grants nothing: tenant access follows the account id."""

from contextlib import contextmanager

import pytest

from root.services import user_rename
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User
from shared.security.namespace_rbac import find_member

pytestmark = pytest.mark.unit


@pytest.fixture
def workspace(root_db, tenant_db, monkeypatch):
    alice = User(name="alice", email="alice@corp.com", password=None, email_verified=True)
    bob = User(name="bob", email="bob@corp.com", password=None, email_verified=True)
    ns = Namespace(name="acme", createdBy="alice")
    alice.namespaces.append(ns)
    bob.namespaces.append(ns)
    root_db.add_all([alice, bob, ns])
    root_db.commit()
    admin, member = Role(name="admin"), Role(name="user")
    tenant_db.add_all(
        [
            NamespaceUser(name="alice", user_id=alice.id, roles=[admin]),
            NamespaceUser(name="bob", user_id=bob.id, roles=[member]),
        ]
    )
    tenant_db.commit()

    @contextmanager
    def scope(_name):
        yield tenant_db

    monkeypatch.setattr(user_rename, "session_scope", scope)
    return alice, bob, ns


def test_taking_a_renamed_admins_old_name_grants_nothing(root_db, tenant_db, workspace):
    alice, bob, _ = workspace

    user_rename.rename_user(root_db, alice, "alice2")
    tenant_db.query(NamespaceUser).filter_by(user_id=bob.id).delete()  # bob's row is gone too
    tenant_db.commit()
    user_rename.rename_user(root_db, bob, "alice")

    assert find_member(tenant_db, bob.id) is None
    assert {r.name for r in find_member(tenant_db, alice.id).roles} == {"admin"}


def test_rename_carries_the_display_name_to_tenants_and_created_namespaces(
    root_db, tenant_db, workspace
):
    alice, _, ns = workspace

    user_rename.rename_user(root_db, alice, "alice2")

    assert find_member(tenant_db, alice.id).name == "alice2"
    root_db.refresh(ns)
    assert ns.createdBy == "alice2"


def test_an_orphan_row_never_blocks_a_new_member_with_its_name(tenant_db):
    from shared.security.namespace_rbac import drop_orphan_named

    tenant_db.add(NamespaceUser(name="carol", user_id=None))
    tenant_db.commit()

    drop_orphan_named(tenant_db, "carol")
    tenant_db.add(NamespaceUser(name="carol", user_id=99))
    tenant_db.commit()

    assert find_member(tenant_db, 99).name == "carol"


def test_a_real_members_row_is_never_dropped(tenant_db):
    from shared.security.namespace_rbac import drop_orphan_named

    tenant_db.add(NamespaceUser(name="dave", user_id=7))
    tenant_db.commit()

    drop_orphan_named(tenant_db, "dave")

    assert find_member(tenant_db, 7) is not None
