"""A guessable signing key never reaches production."""

import pytest

from shared.settings import weak_secret

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "value",
    ["", "change-this-secret-key", "mysecret", "a" * 64, "abcabcabcabcabcabcabcabcabcabcabc"],
)
def test_weak_secrets_are_refused(value):
    assert weak_secret(value) is True


def test_a_random_key_passes():
    assert weak_secret("8f3k2Lq9ZpX7vR1tW5yB0nM4cJ6hD2sG") is False
