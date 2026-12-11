"""Password guessing is limited per account, not only per IP."""

import pytest
from fastapi import HTTPException

from root.services import password_login
from shared.models.User import User
from shared.security.passwords import hash_password

pytestmark = pytest.mark.unit


@pytest.fixture
def account(root_db, mock_redis, monkeypatch):
    monkeypatch.setattr(password_login, "get_redis", lambda: mock_redis)
    monkeypatch.setattr(password_login, "_FAIL_LIMIT", 3)
    user = User(name="ada", email="ada@corp.com", password=hash_password("right-pass-123"))
    root_db.add(user)
    root_db.commit()
    return user


def _try(root_db, password):
    try:
        password_login.authenticate_password(root_db, "ada@corp.com", password, "1.2.3.4")
        return 200
    except HTTPException as exc:
        return exc.status_code


def test_after_the_limit_even_the_right_password_is_refused(root_db, account):
    assert [_try(root_db, "wrong") for _ in range(3)] == [401, 401, 401]

    assert _try(root_db, "right-pass-123") == 429


def test_a_successful_login_clears_the_count(root_db, account):
    _try(root_db, "wrong")
    _try(root_db, "wrong")

    assert _try(root_db, "right-pass-123") == 200
    assert [_try(root_db, "wrong") for _ in range(3)] == [401, 401, 401]


def test_a_wrong_password_for_a_known_account_is_audited(root_db, account):
    from root.models.AdminAuditEvent import AdminAuditEvent

    _try(root_db, "wrong")
    try:
        password_login.authenticate_password(root_db, "nobody@corp.com", "x", "1.2.3.4")
    except HTTPException:
        pass

    # Only the known account: unknown addresses are never stored.
    [event] = root_db.query(AdminAuditEvent).all()
    assert (event.action, event.actor_user_id, event.ip) == (
        "auth.login_failed",
        account.id,
        "1.2.3.4",
    )
    assert event.details == {"method": "password", "app": "customer"}


def test_sign_ins_are_audited(root_db, account):
    from root.models.AdminAuditEvent import AdminAuditEvent
    from root.services.audit_events import record_sign_in

    record_sign_in(root_db, account, "github", "5.6.7.8")

    [event] = root_db.query(AdminAuditEvent).all()
    assert (event.action, event.target_id, event.details) == (
        "auth.login",
        str(account.id),
        {"method": "github", "app": "customer"},
    )


def test_old_platform_audit_rows_are_pruned(root_db, account):
    from datetime import UTC, datetime, timedelta

    from root.models.AdminAuditEvent import AdminAuditEvent
    from root.services.audit_events import prune

    now = datetime(2026, 11, 21, tzinfo=UTC)
    for age in (400, 10):
        event = AdminAuditEvent(
            action="auth.login", target_type="user", target_id="1", actor_label="ada@corp.com"
        )
        root_db.add(event)
        root_db.flush()
        event.created_at = now - timedelta(days=age)
    root_db.commit()

    assert prune(root_db, now, 0) == 0
    assert prune(root_db, now, 365) == 1
    assert root_db.query(AdminAuditEvent).count() == 1
