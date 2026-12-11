"""``root.cli community grant-admin|reset-2fa``: operator recovery for the community edition."""

from argparse import Namespace as Args
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from root import cli_community
from root.models.AdminAuditEvent import AdminAuditEvent
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User
from shared.models.UserTOTP import UserTOTP

pytestmark = pytest.mark.unit


@pytest.fixture
def env(community, root_db, tenant_db, secret_key):
    @contextmanager
    def root_scope(_name):
        yield root_db

    @contextmanager
    def tenant_scope(_name):
        yield tenant_db

    ns = Namespace(name="community", createdBy="system")
    root_db.add(ns)
    root_db.commit()
    with (
        patch.object(cli_community, "session_scope", root_scope),
        patch("root.services.tenant_provisioner.session_scope", tenant_scope),
        patch("root.cli_community.NamespaceCache.invalidate_user"),
        patch("root.cli_community.end_sessions", wraps=cli_community.end_sessions) as ended,
        patch("shared.security.user_sessions.delete_all_refresh_tokens_for_user"),
    ):
        yield ns, ended


def _user(root_db, email="a@example.com", name="alice", **kw):
    u = User(name=name, email=email, password="x", email_verified=True, **kw)
    root_db.add(u)
    root_db.commit()
    return u


def _roles(tenant_db, user):
    nu = tenant_db.query(NamespaceUser).filter_by(user_id=user.id).one()
    return {r.name for r in nu.roles}


def test_grant_admin_existing_member(env, root_db, tenant_db, capsys):
    ns, _ = env
    u = _user(root_db)
    u.namespaces.append(ns)
    tenant_db.add(NamespaceUser(name="alice", user_id=u.id, roles=[]))
    root_db.commit()
    assert cli_community.cmd_grant_admin(Args(user="A@Example.com")) == 0
    assert _roles(tenant_db, u) == {"admin"}
    assert len(u.namespaces) == 1
    ev = root_db.query(AdminAuditEvent).one()
    assert (ev.action, ev.actor_label) == ("community.grant_admin", "cli")
    assert "alice" in capsys.readouterr().out


def test_grant_admin_non_member_adds_membership(env, root_db, tenant_db):
    ns, _ = env
    u = _user(root_db)
    assert cli_community.cmd_grant_admin(Args(user="alice")) == 0  # by name
    assert ns in u.namespaces
    assert _roles(tenant_db, u) == {"admin"}
    assert tenant_db.query(Role).filter_by(name="admin").count() == 1


def test_grant_admin_unknown_user_returns_1(env, capsys):
    assert cli_community.cmd_grant_admin(Args(user="nobody")) == 1
    assert "not found" in capsys.readouterr().out


def test_grant_admin_disabled_user_returns_1(env, root_db, capsys):
    _user(root_db, disabled_at=datetime.now(UTC))
    assert cli_community.cmd_grant_admin(Args(user="alice")) == 1
    assert "user is disabled" in capsys.readouterr().out


def test_reset_2fa_removes_totp(env, root_db):
    _, ended = env
    u = _user(root_db)
    totp = UserTOTP(user_id=u.id, _secret_encrypted="enc", enabled=True)
    root_db.add(totp)
    root_db.commit()
    before = u.token_version
    assert cli_community.cmd_reset_2fa(Args(user="a@example.com")) == 0
    root_db.refresh(u)
    assert root_db.query(UserTOTP).count() == 0
    assert u.token_version == before + 1
    ended.assert_called_once()
    assert root_db.query(AdminAuditEvent).one().action == "community.reset_2fa"


def test_reset_2fa_unknown_user_returns_1(env):
    assert cli_community.cmd_reset_2fa(Args(user="nobody")) == 1


def test_cli_refuses_in_cloud(monkeypatch, capsys):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    assert cli_community.cmd_grant_admin(Args(user="x")) == 2
    assert cli_community.cmd_reset_2fa(Args(user="x")) == 2
    assert "community edition only" in capsys.readouterr().out


def test_parser_wires_community_commands():
    from root.cli import build_parser

    a = build_parser().parse_args(["community", "grant-admin", "bob"])
    assert (a.command, a.action, a.user) == ("community", "grant-admin", "bob")


def test_grant_admin_ambiguous_email_and_name_returns_1(env, root_db, capsys):
    _user(root_db, email="bob@example.com", name="bob")
    other = _user(root_db, email="o@example.com", name="bob@example.com")
    assert cli_community.cmd_grant_admin(Args(user="bob@example.com")) == 1
    assert "ambiguous user" in capsys.readouterr().out
    assert other.namespaces == []
    assert root_db.query(AdminAuditEvent).count() == 0


def test_grant_admin_name_fallback_when_no_email_matches(env, root_db):
    ns, _ = env
    u = _user(root_db, email="z@example.com", name="zed")
    assert cli_community.cmd_grant_admin(Args(user="zed")) == 0
    assert ns in u.namespaces


def test_delete_user_refuses_in_cloud(env, monkeypatch):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    assert cli_community.cmd_delete_user(Args(user="x")) == 2


@contextmanager
def _deletion_patches(tenant_db):
    @contextmanager
    def tenant_scope(_name):
        yield tenant_db

    with (
        patch("root.services.account_deletion.session_scope", tenant_scope),
        patch("root.services.account_deletion.detach_user_from_namespaces", return_value=[]),
        patch("root.services.account_deletion.finalize_namespace_departures"),
        patch("root.services.account_deletion.invalidate_otp"),
        patch("root.services.account_deletion.NamespaceCache"),
        patch("shared.security.user_sessions.advisory_lock") as lock,
    ):
        lock.return_value.__enter__.return_value = True
        yield


def test_delete_user_removes_account_and_audits(env, root_db, tenant_db):
    u = _user(root_db, disabled_at=datetime.now(UTC))
    uid = u.id
    with _deletion_patches(tenant_db):
        assert cli_community.cmd_delete_user(Args(user="alice")) == 0
    assert root_db.get(User, uid) is None
    assert root_db.query(AdminAuditEvent).one().action == "community.delete_user"


def test_delete_user_refuses_last_admin(env, root_db, tenant_db, capsys):
    u = _user(root_db)
    admin = Role(name="admin", endpoints={"roles": "rw"})
    tenant_db.add(NamespaceUser(name="alice", user_id=u.id, roles=[admin]))
    tenant_db.commit()
    with _deletion_patches(tenant_db):
        assert cli_community.cmd_delete_user(Args(user="alice")) == 1
    assert root_db.get(User, u.id) is not None
    assert "last_admin" in capsys.readouterr().out
