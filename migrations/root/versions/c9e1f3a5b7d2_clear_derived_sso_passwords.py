"""Clear the guessable passwords given to users created through tenant SSO

Revision ID: c9e1f3a5b7d2
Revises: b2d4f6a80c32
Create Date: 2026-09-26

Until now a user first seen through a namespace's SSO connection was stored
with ``password = bcrypt("sso_<provider>_<email>")``. Password login only
refuses a NULL password, so anyone who knew such a user's email could sign in
with that derived string. New SSO users are created with no password (see
``tenant/services/sso_login.find_or_create_user``); this clears the existing
ones.

Only a hash that verifies against the derived string is cleared, so a user who
later set a real password through the set-password flow keeps it. Cleared users
sign in through their IdP, or set a password with the set-password flow.
"""

from collections.abc import Sequence

import bcrypt
import sqlalchemy as sa
from alembic import op

revision: str = "c9e1f3a5b7d2"
down_revision: str | None = "b2d4f6a80c32"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_derived(email: str, provider: str, stored: str) -> bool:
    try:
        return bcrypt.checkpw(f"sso_{provider}_{email}".encode(), stored.encode())
    except ValueError:  # not a bcrypt hash (legacy pbkdf2 or plain token)
        return False


def upgrade() -> None:
    bind = op.get_bind()
    # ponytail: one bcrypt check per SSO user with a password, in Python; fine
    # for thousands of rows, batch it if a root DB ever holds far more.
    rows = bind.execute(
        sa.text(
            "SELECT id, email, oauth_provider, password FROM users "
            "WHERE oauth_provider IS NOT NULL AND password IS NOT NULL"
        )
    ).fetchall()
    derived = [row.id for row in rows if _is_derived(row.email, row.oauth_provider, row.password)]
    if derived:
        bind.execute(
            sa.text("UPDATE users SET password = NULL WHERE id IN :ids").bindparams(
                sa.bindparam("ids", expanding=True)
            ),
            {"ids": derived},
        )


def downgrade() -> None:
    # Deliberately a no-op: restoring a guessable password would reopen the hole.
    pass
