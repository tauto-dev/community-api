"""widen credential key and index active runs

``credentials.key`` holds the Fernet-encrypted private key. Encryption grows
the value by about a third, so a 4096-bit RSA key no longer fit in
varchar(4096). varchar to text is a metadata-only change in PostgreSQL.

``ix_runs_active`` is a partial index on the runs that are not terminal. The
reconciler asks every tenant for those every minute and almost every row is
terminal, so without it the question was a table scan. Built CONCURRENTLY,
outside the migration transaction, like e7b2d4f6a8c1.

Revision ID: 3b607a4243be
Revises: eab4fe2f76ad
Create Date: 2026-11-16 20:03:00.503705

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "3b607a4243be"
down_revision: Union[str, None] = "eab4fe2f76ad"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIVE = sa.text("status NOT IN ('succeeded', 'failed', 'cancelled')")


def upgrade() -> None:
    op.alter_column(
        "credentials",
        "key",
        existing_type=sa.VARCHAR(length=4096),
        type_=sa.Text(),
        existing_nullable=False,
    )
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_runs_active",
            "runs",
            ["id"],
            unique=False,
            postgresql_where=_ACTIVE,
            postgresql_concurrently=True,
            if_not_exists=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_runs_active",
            table_name="runs",
            postgresql_concurrently=True,
            if_exists=True,
        )
    # Fails if a stored key is longer than 4096 characters, which is the point
    # of the upgrade: check before downgrading.
    op.alter_column(
        "credentials",
        "key",
        existing_type=sa.Text(),
        type_=sa.VARCHAR(length=4096),
        existing_nullable=False,
    )
