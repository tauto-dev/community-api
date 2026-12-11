from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from root.models.Invitation import Invitation  # noqa: F401  (table registered)
from root.services.account_deletion import delete_own_account
from shared.database.locks import lock_key
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.security.user_sessions import end_sessions

ADMIN = {"roles": "rw"}


def _tenant(tenant_db, *admins):
    role = Role(name="admin", endpoints=ADMIN)
    tenant_db.add(role)
    tenant_db.add_all(
        NamespaceUser(name=getattr(a, "name", a), user_id=getattr(a, "id", None), roles=[role])
        for a in admins
    )
    tenant_db.flush()

    @contextmanager
    def scope(_name):
        yield tenant_db

    return patch("root.services.account_deletion.session_scope", scope)


@pytest.fixture(autouse=True)
def lock(monkeypatch):
    mock = MagicMock()
    held = {"ok": True}

    @contextmanager
    def fake(*args, **kw):
        mock(*args, **kw)
        yield held["ok"]

    monkeypatch.setattr("shared.security.user_sessions.advisory_lock", fake)
    mock.held = held
    return mock


def _delete(root_db, user):
    with (
        patch("root.services.account_deletion.detach_user_from_namespaces", return_value=[]),
        patch("root.services.account_deletion.finalize_namespace_departures"),
        patch("root.services.account_deletion.invalidate_otp"),
        patch("root.services.account_deletion.NamespaceCache"),
    ):
        delete_own_account(root_db, user)


def test_last_admin_cannot_delete_account(root_db, sample_user, tenant_db, community):
    with _tenant(tenant_db, sample_user):
        with pytest.raises(HTTPException) as e:
            _delete(root_db, sample_user)
    assert e.value.status_code == 409 and e.value.detail == "last_admin"


def test_admin_can_delete_account_when_another_admin_exists(
    root_db, sample_user, tenant_db, community
):
    with _tenant(tenant_db, sample_user, "other"):
        _delete(root_db, sample_user)
    assert root_db.get(type(sample_user), sample_user.id) is None


def test_end_sessions_keeps_account_enabled(root_db, sample_user):
    with patch("shared.security.user_sessions.delete_all_refresh_tokens_for_user"):
        end_sessions(root_db, sample_user.id)
    root_db.commit()
    root_db.refresh(sample_user)
    assert sample_user.disabled_at is None and sample_user.token_version == 1


def test_delete_takes_last_admin_lock(root_db, sample_user, tenant_db, community, lock):
    with _tenant(tenant_db, sample_user, "other"):
        _delete(root_db, sample_user)
    assert lock.call_args.args[1] == lock_key("community:last_admin")


def test_delete_lock_not_acquired_is_503(root_db, sample_user, tenant_db, community, lock):
    lock.held["ok"] = False
    with _tenant(tenant_db, sample_user, "other"), pytest.raises(HTTPException) as e:
        _delete(root_db, sample_user)
    assert e.value.status_code == 503


def test_last_admin_check_uses_user_id_not_drifted_name(root_db, sample_user, tenant_db, community):
    with _tenant(tenant_db, sample_user):
        tenant_db.query(NamespaceUser).update({"name": "renamed-in-tenant"})
        with pytest.raises(HTTPException) as e:
            _delete(root_db, sample_user)
    assert e.value.status_code == 409 and e.value.detail == "last_admin"


def test_last_admin_legacy_row_without_user_id_still_blocks(
    root_db, sample_user, tenant_db, community
):
    with _tenant(tenant_db, sample_user.name):  # row with user_id NULL
        with pytest.raises(HTTPException) as e:
            _delete(root_db, sample_user)
    assert e.value.status_code == 409 and e.value.detail == "last_admin"


def test_pending_invitations_by_name_or_email_die_with_the_account(
    root_db, sample_user, sample_namespace, tenant_db, community
):
    from datetime import UTC, datetime, timedelta

    def inv(token, who):
        return Invitation(
            token=token,
            invited_name=who,
            namespace_name=sample_namespace.name,
            expires_at=datetime.now(UTC) + timedelta(days=1),
            roles=[],
        )

    root_db.add_all(
        [
            inv("a", sample_user.name),
            inv("b", sample_user.email.upper()),
            inv("c", "someone-else"),
        ]
    )
    root_db.commit()
    with _tenant(tenant_db, sample_user, "other"):
        _delete(root_db, sample_user)
    assert [i.token for i in root_db.query(Invitation).all()] == ["c"]
