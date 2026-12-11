"""Password hashing.

New hashes are bcrypt. Hashes written by passlib's ``pbkdf2_sha256`` (older
accounts, the admin seed) still verify, via the stdlib, so passlib is no longer
a dependency; ``needs_rehash`` lets login upgrade them to bcrypt.
"""

import base64
import hashlib
import hmac

import bcrypt

# bcrypt ignores (bcrypt>=5: rejects) anything past 72 bytes.
BCRYPT_MAX_BYTES = 72
_PBKDF2_PREFIX = "$pbkdf2-sha256$"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _ab64_decode(data: str) -> bytes:
    # passlib's "adapted base64": '.' instead of '+', no padding.
    data = data.replace(".", "+")
    return base64.b64decode(data + "=" * (-len(data) % 4))


def _verify_pbkdf2_sha256(password: str, stored: str) -> bool:
    # $pbkdf2-sha256$<rounds>$<salt>$<checksum>
    _, _, rounds, salt, checksum = stored.split("$")
    expected = _ab64_decode(checksum)
    derived = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), _ab64_decode(salt), int(rounds), len(expected)
    )
    return hmac.compare_digest(derived, expected)


def verify_password(password: str, stored: str | None) -> bool:
    """True when *password* matches *stored*; False for no hash or an unknown format."""
    if not stored:
        return False
    try:
        if stored.startswith("$2"):
            return bcrypt.checkpw(password.encode("utf-8"), stored.encode("utf-8"))
        if stored.startswith(_PBKDF2_PREFIX):
            return _verify_pbkdf2_sha256(password, stored)
    except (ValueError, TypeError):
        return False
    return False


def needs_rehash(stored: str) -> bool:
    return not stored.startswith("$2")
