"""Password hashing: bcrypt for new hashes, passlib pbkdf2_sha256 hashes still verify.

The pbkdf2 references below were produced by passlib 1.7.4 before it was
removed, so they pin compatibility with hashes already stored in the root DB.
"""

import pytest

from shared.security.passwords import hash_password, needs_rehash, verify_password

pytestmark = pytest.mark.unit

PASSLIB_HASHES = [
    (
        "testpassword123",
        "$pbkdf2-sha256$29000$O2cMgbCWUiol5NybMwYA4A$wfcXoLivp.reEvv1F3VovLIPq5dRecnlVppAsWLRDLQ",
    ),
    (
        "pässwörd-ñ 🎉",
        "$pbkdf2-sha256$29000$tjYmpPR.r1XK.V9rrXUOAQ$kcHDkXKZYzlqgay1pL9iPXKDDAUaI.BCQRZb98uh2AE",
    ),
    # Salt made of '.' characters, passlib's substitute for '+'.
    (
        "abc",
        "$pbkdf2-sha256$1000$./.../.../.../.../.../..$.gyo6RkolRMANeGbAptomDchWLakHWEUkXbYUUCrh.A",
    ),
]


@pytest.mark.parametrize(("password", "stored"), PASSLIB_HASHES)
def test_passlib_pbkdf2_hashes_still_verify(password, stored):
    assert verify_password(password, stored)
    assert not verify_password(password + "x", stored)
    assert needs_rehash(stored)


def test_new_hashes_are_bcrypt_and_verify():
    stored = hash_password("s3cret-pw")

    assert stored.startswith("$2")
    assert verify_password("s3cret-pw", stored)
    assert not verify_password("wrong", stored)
    assert not needs_rehash(stored)


@pytest.mark.parametrize(
    "stored",
    [None, "", "plaintext", "$pbkdf2-sha256$broken", "$pbkdf2-sha256$x$y$z", "$2b$garbage"],
)
def test_missing_or_malformed_hashes_never_verify(stored):
    assert not verify_password("anything", stored)
