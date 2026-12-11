"""Tests for the shared ``roles:w`` holder helpers.

These back the lockout floor on four tenant guards and both root-side departure
paths, so "who can administer this namespace" has exactly one definition. The
predicate deliberately goes through ``has_required_permission`` rather than a
substring test — see ``test_holders_counts_action_array_roles``.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared.security.namespace_rbac import grants_roles_write, roles_write_holders

pytestmark = pytest.mark.unit


def _role(name, endpoints):
    return SimpleNamespace(name=name, endpoints=endpoints)


def _user(name, roles, is_active=True):
    return SimpleNamespace(name=name, roles=roles, is_active=is_active)


def _session(users):
    db = MagicMock()
    db.query.return_value.options.return_value.all.return_value = users
    return db


ADMIN = _role("admin", {"roles": "rw"})
VIEWER = _role("viewer", {"roles": "r"})
NO_ROLES_KEY = _role("runner", {"projects": "rw"})


def test_grants_roles_write_requires_the_w_flag():
    assert grants_roles_write([ADMIN]) is True
    assert grants_roles_write([VIEWER]) is False
    assert grants_roles_write([NO_ROLES_KEY]) is False
    assert grants_roles_write([]) is False


def test_grants_roles_write_tolerates_missing_endpoints():
    assert grants_roles_write([_role("broken", None)]) is False


def test_grants_roles_write_is_true_when_any_role_grants_it():
    assert grants_roles_write([VIEWER, NO_ROLES_KEY, ADMIN]) is True


def test_holders_returns_only_users_with_roles_write():
    db = _session([_user("ada", [ADMIN]), _user("bob", [VIEWER]), _user("cy", [])])
    assert roles_write_holders(db) == {"ada"}


def test_holders_skips_unnamed_users():
    db = _session([_user(None, [ADMIN]), _user("ada", [ADMIN])])
    assert roles_write_holders(db) == {"ada"}


def test_holders_is_empty_when_nobody_can_manage_roles():
    db = _session([_user("bob", [VIEWER]), _user("cy", [NO_ROLES_KEY])])
    assert roles_write_holders(db) == set()


def test_holders_counts_action_array_roles():
    """A role storing ``["read", "write"]`` grants roles:w just as ``"rw"`` does.

    ``normalize_role_endpoints`` accepts both forms and ``Role.endpoints`` is a
    ``PickleType`` with no shape enforcement, so both reach the database. The
    substring test this predicate replaced evaluated ``"w" in ["read", "write"]``
    as False and silently treated a real administrator as a non-holder — which,
    in the guards that consume this, would have let the last one be removed.
    """
    array_admin = _role("admin", {"roles": ["read", "write"]})

    assert grants_roles_write([array_admin]) is True
    assert roles_write_holders(_session([_user("ada", [array_admin])])) == {"ada"}
