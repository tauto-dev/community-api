"""enforce NOT NULL on columns the models already require

The models declare these ten columns non-optional, so application code reads
them as always-present — but the chain has always created them nullable, and
``shared/database/migrations/drift.py`` filters nullable-only changes out of
every generated revision. The result is a database that legitimately permits
``NULL`` where the code assumes a value, and no migration has ever been able to
say so.

The filter exists for a good reason: a bare ``SET NOT NULL`` aborts on rows that
are already NULL. So every column here is backfilled first, and only then
constrained. That order is not optional — ``auto_migrate_root()`` runs inside
``root/app.py``'s lifespan and raises on failure, so a migration that trips on
data takes down every replica at boot rather than failing a deploy step.

Each column is guarded on its current nullability, so this is a no-op against a
database that is already correct, and safe to re-run after a partial failure.

``invitations.roles`` is Fernet-encrypted ``bytea`` with no meaningful default;
a NULL there is already a broken invitation. It is backfilled with an empty
value, which grants no roles — the safe reading of "unknown".

Revision ID: a1c3e5f70b21
Revises: 14b553dc696f
Create Date: 2026-08-07

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a1c3e5f70b21"
down_revision: str | None = "14b553dc696f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# (table, column, type, backfill literal). The literals are fixed strings in
# this module — never interpolated from input — so composing them into SQL is
# safe here.
_COLUMNS: list[tuple[str, str, sa.types.TypeEngine, str]] = [
    ("users", "createdAt", sa.DateTime(timezone=True), "now()"),
    ("users", "updatedAt", sa.DateTime(timezone=True), "now()"),
    ("namespaces", "createdAt", sa.DateTime(timezone=True), "now()"),
    ("api_tokens", "createdAt", sa.DateTime(timezone=True), "now()"),
    ("api_tokens", "updatedAt", sa.DateTime(timezone=True), "now()"),
    ("invitations", "createdAt", sa.DateTime(timezone=True), "now()"),
    ("invitations", "used", sa.Boolean(), "false"),
    ("invitations", "roles", sa.LargeBinary(), "''::bytea"),
    ("user_totp", "created_at", sa.DateTime(timezone=True), "now()"),
    ("user_totp", "updated_at", sa.DateTime(timezone=True), "now()"),
]


def _nullability(connection, table: str, column: str) -> str | None:
    """``'YES'``/``'NO'``, or ``None`` when the column does not exist."""
    return connection.execute(
        sa.text(
            "SELECT is_nullable FROM information_schema.columns "
            " WHERE table_name = :table AND column_name = :column"
        ),
        {"table": table, "column": column},
    ).scalar()


def upgrade() -> None:
    connection = op.get_bind()

    for table, column, column_type, filler in _COLUMNS:
        if _nullability(connection, table, column) != "YES":
            # Absent, or already NOT NULL — nothing to do either way.
            continue

        connection.execute(
            sa.text(f'UPDATE "{table}" SET "{column}" = {filler} WHERE "{column}" IS NULL')
        )
        op.alter_column(table, column, existing_type=column_type, nullable=False)


def downgrade() -> None:
    connection = op.get_bind()

    # Values written by the backfill are deliberately left in place: they cannot
    # be told apart from real ones, and re-NULLing them would destroy data.
    for table, column, column_type, _ in reversed(_COLUMNS):
        if _nullability(connection, table, column) != "NO":
            continue
        op.alter_column(table, column, existing_type=column_type, nullable=True)
