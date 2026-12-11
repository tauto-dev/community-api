from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from shared.models.User import User
from shared.models.UserActivityDaily import UserActivityDaily
from shared.security.activity import mark_active
from shared.security.auth import check_session_user
from shared.security.two_factor import check_2fa_requirement

pytestmark = pytest.mark.unit


@pytest.fixture
def user(root_db):
    u = User(name="ann", email="ann@example.com", email_verified=True, token_version=2)
    root_db.add(u)
    root_db.commit()
    return u


def test_mark_active_records_one_row_per_day(root_db, user):
    mark_active(root_db, user.id)
    mark_active(root_db, user.id)

    rows = root_db.query(UserActivityDaily).filter_by(user_id=user.id).all()
    assert [r.day for r in rows] == [datetime.now(UTC).date()]


def test_mark_active_never_raises(root_db, mocker):
    mocker.patch.object(root_db, "get_bind", side_effect=RuntimeError("db down"))

    mark_active(root_db, 1)


def test_disabled_user_cannot_log_in(root_db, user, secret_key):
    user.disabled_at = datetime.now(UTC)

    with pytest.raises(HTTPException) as exc:
        check_2fa_requirement(user, root_db, secret_key)

    assert exc.value.status_code == 403


def test_disabled_user_session_is_refused(user):
    user.disabled_at = datetime.now(UTC)

    with pytest.raises(HTTPException) as exc:
        check_session_user({"tv": 2}, user)

    assert exc.value.status_code == 403


def test_login_marks_user_active(root_db, user, secret_key):
    response = check_2fa_requirement(user, root_db, secret_key)

    assert "data" in response
    assert root_db.query(UserActivityDaily).filter_by(user_id=user.id).count() == 1
