from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from root.services.token_permissions import (
    collect_role_permissions,
    get_namespace_token_permissions,
    validate_requested_permissions,
)
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role

pytestmark = pytest.mark.unit


def _role(endpoints):
    return SimpleNamespace(endpoints=endpoints)


def test_collect_role_permissions_unions_actions_per_resource():
    permissions = collect_role_permissions(
        [
            _role({"projects": "r", "hosts": ["read"]}),
            _role({"projects": "wd", "roles": "rw"}),
        ]
    )

    assert permissions == {
        "hosts": ["read"],
        "projects": ["read", "write", "delete"],
        "roles": ["read", "write"],
    }


def test_collect_role_permissions_ignores_empty_role_grants():
    assert collect_role_permissions([_role(None), _role({}), _role({"projects": ""})]) == {}


def test_get_namespace_token_permissions_uses_only_selected_tenant(mocker, tenant_db, sample_user):
    reader = Role(name="reader", endpoints={"projects": "r"}, createdBy="admin")
    deployer = Role(name="deployer", endpoints={"projects": "wd"}, createdBy="admin")
    tenant_db.add_all([reader, deployer])
    tenant_db.flush()
    tenant_db.add(
        NamespaceUser(name=sample_user.name, user_id=sample_user.id, roles=[reader, deployer])
    )
    tenant_db.commit()

    @contextmanager
    def tenant_session(_namespace):
        yield tenant_db

    mocker.patch(
        "root.services.token_permissions.DatabaseManager.database_exists",
        return_value=True,
    )
    mocker.patch(
        "root.services.token_permissions.session_scope",
        side_effect=tenant_session,
    )

    permissions = get_namespace_token_permissions(
        sample_user,
        SimpleNamespace(name="selected-namespace"),
    )

    assert permissions == {"projects": ["read", "write", "delete"]}


def test_validate_requested_permissions_accepts_subset():
    allowed = {"projects": ["read", "write"], "hosts": ["read"]}

    assert validate_requested_permissions({"projects": ["read"]}, allowed) == {"projects": ["read"]}


@pytest.mark.parametrize(
    ("requested", "detail"),
    [
        ({"roles": ["read"]}, "roles"),
        ({"projects": ["delete"]}, "projects:delete"),
    ],
)
def test_validate_requested_permissions_rejects_permission_escalation(requested, detail):
    with pytest.raises(PermissionError, match=detail):
        validate_requested_permissions(requested, {"projects": ["read", "write"]})


def test_validate_requested_permissions_rejects_unknown_actions():
    with pytest.raises(ValueError, match="Invalid action"):
        validate_requested_permissions({"projects": ["execute"]}, {"projects": ["read"]})
