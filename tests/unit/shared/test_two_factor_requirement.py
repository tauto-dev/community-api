"""check_2fa_requirement: the step after any verified sign-in (password, email code, OAuth)."""

import pyotp
import pytest

from shared.models.User import User
from shared.models.UserTOTP import UserTOTP
from shared.security.two_factor import check_2fa_requirement

pytestmark = pytest.mark.unit


@pytest.fixture
def user(root_db):
    user = User(name="ada", email="ada@example.com", password=None)
    root_db.add(user)
    root_db.commit()
    return user


def test_user_without_2fa_gets_a_session(root_db, user, secret_key):
    assert "data" in check_2fa_requirement(user, root_db, secret_key)


def test_user_who_turned_on_2fa_is_challenged(root_db, user, secret_key):
    totp = UserTOTP(user_id=user.id, _secret_encrypted="", enabled=True)
    totp.secret = pyotp.random_base32()
    root_db.add(totp)
    root_db.commit()

    result = check_2fa_requirement(user, root_db, secret_key)

    assert result["requires_2fa"] is True
    assert "data" not in result
