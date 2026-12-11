"""index runs play_id

`runs.play_id` is a foreign key with ON DELETE SET NULL and had no index, so
deleting a play scanned the whole runs table of that tenant.

Built CONCURRENTLY, outside the migration transaction, like e7b2d4f6a8c1: a
plain CREATE INDEX blocks writes to runs for the whole build while
auto-migration rolls through every tenant database. IF NOT EXISTS keeps it
safe where the index was created by hand.

Revision ID: eab4fe2f76ad
Revises: b5c7e9d1f324
Create Date: 2026-11-12 20:29:36.890266

"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "eab4fe2f76ad"
down_revision: Union[str, None] = "b5c7e9d1f324"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            op.f("ix_runs_play_id"),
            "runs",
            ["play_id"],
            postgresql_concurrently=True,
            if_not_exists=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            op.f("ix_runs_play_id"),
            table_name="runs",
            postgresql_concurrently=True,
            if_exists=True,
        )
