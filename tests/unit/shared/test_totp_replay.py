"""A TOTP code is single use: replaying it inside its validity window fails."""

from types import SimpleNamespace

import pyotp
import pytest
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError

from shared.security import totp

pytestmark = pytest.mark.unit


@pytest.fixture
def db_totp():
    return SimpleNamespace(user_id=7, secret=pyotp.random_base32(), backup_codes=[])


def test_a_code_is_accepted_once(db_totp):
    code = pyotp.TOTP(db_totp.secret).now()

    assert totp.accept_totp_code(db_totp, code) is True
    assert totp.accept_totp_code(db_totp, code) is False


def test_sign_in_refuses_a_replayed_code(db_totp):
    code = pyotp.TOTP(db_totp.secret).now()
    totp.require_totp_or_backup(db_totp, code)

    with pytest.raises(HTTPException) as exc:
        totp.require_totp_or_backup(db_totp, code)
    assert exc.value.status_code == 401


def test_the_same_code_for_another_user_is_not_blocked(db_totp):
    other = SimpleNamespace(user_id=8, secret=db_totp.secret, backup_codes=[])
    code = pyotp.TOTP(db_totp.secret).now()

    assert totp.accept_totp_code(db_totp, code) is True
    assert totp.accept_totp_code(other, code) is True


def test_redis_outage_fails_closed(db_totp, monkeypatch):
    def down():
        raise RedisConnectionError("down")

    class Down:
        def set(self, *a, **k):
            down()

    monkeypatch.setattr(totp, "get_redis", Down)

    with pytest.raises(HTTPException) as exc:
        totp.accept_totp_code(db_totp, pyotp.TOTP(db_totp.secret).now())
    assert exc.value.status_code == 503
