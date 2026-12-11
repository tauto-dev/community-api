"""Succession: who inherits a workspace when its last administrator leaves.

Deleting an account is a right and is never blocked, so where a departure would
strand a namespace, administration is handed to another member instead. These
run against the real tenant schema, because the thing most worth getting wrong
here — who the candidate query actually returns — lives in the query.
"""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from root.services.namespace_governance import (
    assert_departure_keeps_an_administrator,
    transfer_administration_if_needed,
)
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role

pytestmark = pytest.mark.unit

DEPARTING = "ada"


USER_IDS = {DEPARTING: 1, "bob": 2, "cy": 3}


@pytest.fixture
def tenant(tenant_db):
    """A tenant DB holding the built-in admin role and three members."""
    admin = Role(name="admin", endpoints={"roles": "rw"})
    viewer = Role(name="viewer", endpoints={"roles": "r"})
    tenant_db.add_all([admin, viewer])
    tenant_db.flush()

    for name in (DEPARTING, "bob", "cy"):
        member = NamespaceUser(name=name, user_id=USER_IDS[name])
        member.roles.append(admin if name == DEPARTING else viewer)
        tenant_db.add(member)
    tenant_db.commit()
    return tenant_db


@contextmanager
def _governance_patches(tenant_db, holders, db_exists=True):
    @contextmanager
    def fake_session_scope(_name):
        yield tenant_db

    with (
        patch("root.services.namespace_governance.session_scope", side_effect=fake_session_scope),
        patch(
            "root.services.namespace_governance.DatabaseManager.database_exists",
            return_value=db_exists,
        ),
        patch(
            "root.services.namespace_governance.roles_write_holders",
            return_value=set(holders),
        ),
    ):
        yield


def _namespace(created_by, member_count=3, name="teamone"):
    """Stand-in for the root-side Namespace row the guards are handed.

    The creator is matched by account id; an unknown name is an account
    that has gone (99), None is no recorded creator.
    """
    return SimpleNamespace(
        name=name,
        createdBy=created_by,
        created_by_id=None if created_by is None else USER_IDS.get(created_by, 99),
        users=[object()] * member_count,
    )


def test_transfers_to_the_creator_when_they_are_still_a_member(tenant):
    namespace = _namespace(created_by="cy")

    with _governance_patches(tenant, holders={DEPARTING}):
        successor = transfer_administration_if_needed(namespace, DEPARTING)

    assert successor == "cy"
    inheritor = tenant.query(NamespaceUser).filter_by(name="cy").first()
    assert "admin" in [r.name for r in inheritor.roles]


def test_never_transfers_to_the_departing_user_even_when_they_created_it(tenant):
    """The creator deleting their own account is the case this exists for.

    They are deliberately still a member at this point, so the holder count
    matches the leave path. Handing administration back to the account being
    deleted would be a no-op and leave the workspace exactly as stranded.
    """
    namespace = _namespace(created_by=DEPARTING)

    with _governance_patches(tenant, holders={DEPARTING}):
        successor = transfer_administration_if_needed(namespace, DEPARTING)

    assert successor != DEPARTING
    assert successor == "bob"  # lowest id among the remaining members


def test_falls_back_to_the_earliest_member_when_the_creator_has_left(tenant):
    namespace = _namespace(created_by="someone-who-left")

    with _governance_patches(tenant, holders={DEPARTING}):
        successor = transfer_administration_if_needed(namespace, DEPARTING)

    assert successor == "bob"


def test_falls_back_to_the_earliest_member_when_there_is_no_recorded_creator(tenant):
    """``createdBy`` is nullable and carries no foreign key."""
    namespace = _namespace(created_by=None)

    with _governance_patches(tenant, holders={DEPARTING}):
        successor = transfer_administration_if_needed(namespace, DEPARTING)

    assert successor == "bob"


def test_does_not_transfer_while_another_administrator_remains(tenant):
    namespace = _namespace(created_by="cy")

    with _governance_patches(tenant, holders={DEPARTING, "bob"}):
        successor = transfer_administration_if_needed(namespace, DEPARTING)

    assert successor is None


def test_does_not_transfer_for_a_sole_member(tenant):
    """The orphan path owns this: there is nobody left to hand anything to."""
    namespace = _namespace(created_by=DEPARTING, member_count=1)

    with _governance_patches(tenant, holders={DEPARTING}):
        successor = transfer_administration_if_needed(namespace, DEPARTING)

    assert successor is None


def test_does_not_transfer_when_the_tenant_database_is_gone(tenant):
    namespace = _namespace(created_by="cy")

    with _governance_patches(tenant, holders={DEPARTING}, db_exists=False):
        successor = transfer_administration_if_needed(namespace, DEPARTING)

    assert successor is None


def test_deletion_survives_a_namespace_with_no_admin_role(tenant_db):
    """Best-effort by contract.

    An account deletion is irreversible; it must never be unwound because a role
    row was missing. The namespace is left needing an operator, and says so in
    the log, but the deletion still completes.
    """
    tenant_db.add(NamespaceUser(name="bob"))
    tenant_db.commit()
    namespace = _namespace(created_by="bob")

    with _governance_patches(tenant_db, holders={DEPARTING}):
        successor = transfer_administration_if_needed(namespace, DEPARTING)

    assert successor is None


def test_leave_guard_and_succession_agree_on_when_a_namespace_is_stranded(tenant):
    """Both paths must read the invariant identically.

    They differ only in what they do about it — the leave path refuses, the
    deletion path repairs — so a state that blocks one must trigger the other.
    """
    namespace = _namespace(created_by="cy")

    with _governance_patches(tenant, holders={DEPARTING}):
        with pytest.raises(Exception) as refused:
            assert_departure_keeps_an_administrator(namespace, DEPARTING)
        assert refused.value.status_code == 423

    with _governance_patches(tenant, holders={DEPARTING, "bob"}):
        assert_departure_keeps_an_administrator(namespace, DEPARTING)  # no raise
        assert transfer_administration_if_needed(namespace, DEPARTING) is None
