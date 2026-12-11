"""Fernet keys can be rotated without losing data encrypted under the old one."""

import pytest
from cryptography.fernet import Fernet

from shared.crypto.fernet import fernet_cipher

pytestmark = pytest.mark.unit


def test_old_data_still_decrypts_after_a_new_key_is_put_in_front():
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    token = fernet_cipher(old).encrypt(b"secret")

    rotated = fernet_cipher(f"{new},{old}")

    assert rotated.decrypt(token) == b"secret"
    # New data is written under the new key only.
    assert fernet_cipher(new).decrypt(rotated.encrypt(b"x")) == b"x"


def test_no_key_is_an_error():
    with pytest.raises(RuntimeError):
        fernet_cipher("")
