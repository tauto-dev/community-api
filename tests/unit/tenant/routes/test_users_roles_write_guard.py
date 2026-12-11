from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared.security.namespace_rbac import grants_roles_write as _grants_roles_write
from shared.security.namespace_rbac import roles_write_holders as _roles_write_holders

pytestmark = pytest.mark.unit


def _role(name, endpoints):
    return SimpleNamespace(name=name, endpoints=endpoints)


def _user(name, roles, is_active=True):
    return SimpleNamespace(name=name, roles=roles, is_active=is_active)


def test_roles_write_holders_finds_only_users_with_roles_write():
    admin_role = _role("admin", {"roles": "rwd"})
    viewer_role = _role("viewer", {"roles": "r"})
    users = [
        _user("alice", [admin_role]),
        _user("bob", [viewer_role]),
    ]
    db = MagicMock()
    db.query.return_value.options.return_value.all.return_value = users

    assert _roles_write_holders(db) == {"alice"}


def test_roles_write_holders_empty_when_nobody_has_write():
    users = [_user("bob", [_role("viewer", {"roles": "r"})])]
    db = MagicMock()
    db.query.return_value.options.return_value.all.return_value = users

    assert _roles_write_holders(db) == set()


def test_grants_roles_write_true_when_any_role_has_write():
    assert _grants_roles_write([_role("viewer", {"roles": "r"}), _role("admin", {"roles": "rw"})])


def test_grants_roles_write_false_when_no_role_has_write():
    assert not _grants_roles_write([_role("viewer", {"roles": "r"})])
    assert not _grants_roles_write([])
