"""``root.cli fernet rotate``: re-encrypt every stored secret under the newest key.

Rotation, end to end:
1. set ``FERNET_SECRET_KEY=<new>,<old>`` everywhere (new data uses <new>,
   old data still decrypts with <old>; see shared/crypto/fernet.py);
2. run this command once: root secrets and the wrapped namespace keys are
   rewritten under <new>, and each tenant's secrets under that namespace's
   own data key (moving any data still under a master key there);
3. set ``FERNET_SECRET_KEY=<new>``.

Each database is rewritten in one transaction: a value that is not a valid
token for any configured key aborts that database, never half of it.
"""

from __future__ import annotations

import argparse

from cryptography.fernet import MultiFernet
from sqlalchemy import text

from shared.crypto.fernet import fernet_cipher, namespace_cipher
from shared.database import ROOT_DB_NAME, DatabaseManager
from shared.database.session import session_scope
from shared.models.Namespace import Namespace

# table -> Fernet-encrypted columns. Not here: sso_connections.scim_token and
# namespaces.token (a hash and a never-decrypted token), Redis-held OIDC
# refresh tokens (they expire on their own).
ROOT_COLUMNS = {
    "user_totp": ("secret_encrypted", "backup_codes_json"),
    "oauth_clients": ("info_encrypted",),
    "namespaces": ("data_key",),  # the wrapped namespace keys
}
TENANT_COLUMNS = {
    "credentials": ("password", "root_password", "key", "token"),
    "sso_connections": ("client_secret",),
    "kubernetes_clusters": ("service_account_token",),
    "connected_networks": ("config",),
}


def rotate_database(
    db_name: str, columns: dict[str, tuple[str, ...]], cipher: MultiFernet | None = None
) -> int:
    """Re-encrypt *columns* of *db_name* under *cipher*'s first key (default: the
    newest master key); return how many values changed."""
    cipher = cipher or fernet_cipher()
    changed = 0
    with session_scope(db_name) as db:
        for table, cols in columns.items():
            for col in cols:
                values = db.execute(
                    # Names come only from ROOT_COLUMNS / TENANT_COLUMNS above, never input.
                    text(f'SELECT DISTINCT "{col}" FROM "{table}" WHERE "{col}" <> \'\'')  # nosec B608
                ).scalars()
                for old in list(values):
                    new = cipher.rotate(old.encode()).decode()
                    db.execute(
                        text(f'UPDATE "{table}" SET "{col}" = :new WHERE "{col}" = :old'),  # nosec B608
                        {"new": new, "old": old},
                    )
                    changed += 1
        db.commit()
    return changed


def cmd_fernet_rotate(_args: argparse.Namespace) -> int:
    print(f"{ROOT_DB_NAME}: {rotate_database(ROOT_DB_NAME, ROOT_COLUMNS)} values re-encrypted")
    with session_scope(ROOT_DB_NAME) as db:
        tenants = [n for (n,) in db.query(Namespace.name).all() if n]
    failed = 0
    for name in tenants:
        if not DatabaseManager.database_exists(name):
            continue
        try:
            # Under the namespace's own data key, created on first use.
            count = rotate_database(name, TENANT_COLUMNS, namespace_cipher(name))
            print(f"{name}: {count} values re-encrypted")
        except Exception as exc:  # noqa: BLE001 — reported, the others still rotate
            failed += 1
            print(f"{name}: FAILED, nothing changed ({type(exc).__name__}: {exc})")
    return 1 if failed else 0
