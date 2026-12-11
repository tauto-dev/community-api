"""The one place Fernet ciphers are built, so keys can be rotated.

``FERNET_SECRET_KEY`` may hold several comma-separated keys, newest first:
data is encrypted with the first and decrypted with any. To rotate, put a new
key in front, re-encrypt (``MultiFernet.rotate``), then drop the old one. A
single key behaves exactly as before.
"""

from __future__ import annotations

from functools import lru_cache

from cryptography.fernet import Fernet, MultiFernet

from shared.env import fernet_secret_key


def fernet_cipher(keys: str | bytes | None = None) -> MultiFernet:
    """A cipher over *keys* (default: ``FERNET_SECRET_KEY``). Raises ValueError
    for a malformed key, RuntimeError when none is set."""
    raw = keys if keys is not None else fernet_secret_key()
    text = raw.decode() if isinstance(raw, bytes) else raw
    parts = [k.strip() for k in text.split(",") if k.strip()]
    if not parts:
        raise RuntimeError("FERNET_SECRET_KEY is required for secret encryption")
    return MultiFernet([Fernet(k) for k in parts])


# ── Per-namespace data keys (envelope encryption) ────────────────────────
#
# Each namespace's secrets are encrypted with its own Fernet key (its "data
# key"), stored in root ``namespaces.data_key`` encrypted by the master key
# above. A ciphertext copied into another tenant does not decrypt there, and
# the purge, which deletes the namespace row, destroys the key. Decryption also
# accepts the master keys, so data written before this existed still reads;
# ``root.cli fernet rotate`` moves it under the namespace key.


def _platform_databases() -> set[str]:
    from shared.database.config import ADMIN_DB_NAME, ROOT_DB_NAME, extra_platform_databases

    return {ROOT_DB_NAME, ADMIN_DB_NAME, *extra_platform_databases()}


@lru_cache(maxsize=1024)
def _unwrapped(wrapped: str, master_keys: str) -> bytes:
    # Keyed by the wrapped value itself: a new or cleared key never hits a stale entry.
    return fernet_cipher(master_keys).decrypt(wrapped.encode())


def _wrapped_data_key(namespace: str) -> str:
    """The namespace's wrapped data key, created on first use (race-safe)."""
    from sqlalchemy import text

    from shared.database import ROOT_DB_NAME
    from shared.database.session import session_scope

    select = text("SELECT data_key FROM namespaces WHERE name = :name")
    with session_scope(ROOT_DB_NAME) as db:
        row = db.execute(select, {"name": namespace}).first()
        if row is None:
            raise RuntimeError(f"no namespace {namespace!r} to hold a data key")
        if row[0]:
            return row[0]
        new = fernet_cipher().encrypt(Fernet.generate_key()).decode()
        db.execute(
            text("UPDATE namespaces SET data_key = :key WHERE name = :name AND data_key IS NULL"),
            {"key": new, "name": namespace},
        )
        db.commit()
        return db.execute(select, {"name": namespace}).scalar_one()  # whoever won the race


def namespace_cipher(namespace: str) -> MultiFernet:
    """Encrypts with *namespace*'s data key; decrypts with it or the master keys."""
    master_keys = fernet_secret_key()
    data_key = _unwrapped(_wrapped_data_key(namespace), master_keys)
    master = fernet_cipher(master_keys)
    return MultiFernet([Fernet(data_key), *master._fernets])


def cipher_for_database(database: str | None) -> MultiFernet:
    """The cipher for secrets stored in *database*: platform DBs (and unknown)
    use the master key, a tenant DB its namespace's data key."""
    if not database or database in _platform_databases():
        return fernet_cipher()
    return namespace_cipher(database)


def cipher_for_session(session) -> MultiFernet:
    """``cipher_for_database`` for a session, computed once per session."""
    cipher = session.info.get("_fernet_cipher")
    if cipher is None:
        cipher = cipher_for_database(session.info.get("database"))
        session.info["_fernet_cipher"] = cipher
    return cipher
