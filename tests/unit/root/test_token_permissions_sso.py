"""API tokens skip the SSO gate later, so they can't be minted before passing it."""

from contextlib import contextmanager

import pytest

from root.services import token_permissions
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.SSOConnection import SSOConnection

pytestmark = pytest.mark.unit


@pytest.fixture
def enforced(tenant_db, sample_user, monkeypatch):
    conn = SSOConnection(
        name="kc",
        provider_type="oidc",
        issuer_url="https://idp",
        client_id="c",
        client_secret="s",
        role_map=None,
        scim_token=None,
        scopes="openid",
        enabled=True,
        enforce_sso=True,
    )
    role = Role(name="dev", endpoints={"projects": "rw"})
    tenant_db.add_all(
        [conn, NamespaceUser(name=sample_user.name, user_id=sample_user.id, roles=[role])]
    )
    tenant_db.commit()

    @contextmanager
    def scope(_name):
        yield tenant_db

    monkeypatch.setattr(token_permissions.DatabaseManager, "database_exists", lambda _n: True)
    monkeypatch.setattr(token_permissions, "session_scope", scope)
    return Namespace(name="acme", createdBy="owner")


def test_no_token_permissions_before_the_sso_gate(enforced, sample_user, monkeypatch):
    monkeypatch.setattr(token_permissions, "is_sso_verified", lambda _u, _ns: False)

    assert token_permissions.get_namespace_token_permissions(sample_user, enforced) == {}


def test_token_permissions_after_the_sso_gate(enforced, sample_user, monkeypatch):
    monkeypatch.setattr(token_permissions, "is_sso_verified", lambda _u, _ns: True)

    assert token_permissions.get_namespace_token_permissions(sample_user, enforced) != {}
