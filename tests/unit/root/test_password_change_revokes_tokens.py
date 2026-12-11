"""A password change ends every session; it must end API tokens too, or a
token minted by whoever had the old password keeps working."""

import pytest

from root.services import account_security
from shared.models.APIToken import APIToken

pytestmark = pytest.mark.unit


def test_confirming_a_new_password_deactivates_the_users_api_tokens(
    root_db, sample_user, sample_namespace, mocker
):
    token = APIToken(
        user_id=sample_user.id,
        namespace_id=sample_namespace.id,
        name="ci",
        token_hash="hash-ci",
        token_last_chars="abcd1234",
    )
    root_db.add(token)
    root_db.commit()
    mocker.patch.object(
        account_security, "verify_otp", return_value={"extra": {"new_password_hash": "new-hash"}}
    )

    account_security.confirm_password(root_db, sample_user.id, "change_password", "123456")

    root_db.refresh(token)
    assert token.is_active is False
    assert sample_user.password == "new-hash"
