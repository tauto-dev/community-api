import pytest
from fastapi import HTTPException

from tenant.services.role_service import _enforce_protected_role_floor

pytestmark = pytest.mark.unit


def test_admin_role_cannot_drop_roles_write():
    with pytest.raises(HTTPException) as exc:
        _enforce_protected_role_floor("admin", {"roles": "r", "projects": "rwd"})
    assert exc.value.status_code == 400


def test_admin_role_cannot_drop_roles_entirely():
    with pytest.raises(HTTPException) as exc:
        _enforce_protected_role_floor("admin", {"projects": "rwd"})
    assert exc.value.status_code == 400


def test_admin_role_keeping_roles_rw_or_more_is_allowed():
    _enforce_protected_role_floor("admin", {"roles": "rw"})
    _enforce_protected_role_floor("admin", {"roles": "rwd"})


def test_non_admin_role_has_no_floor():
    _enforce_protected_role_floor("deployer", {"roles": ""})
    _enforce_protected_role_floor("deployer", {})
