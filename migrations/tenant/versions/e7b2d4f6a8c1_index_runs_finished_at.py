"""index runs.finished_at

The billing usage sweep reads finished runs after a watermark and the admin
KPI rollup reads the last few days of finished runs, on every tick, in every
tenant database. Without an index both scanned the whole runs table.

Built CONCURRENTLY, outside the migration transaction: a plain CREATE INDEX
blocks writes to runs for the whole build, which on a busy tenant stalls run
submission and status updates while auto-migration rolls through every
database. IF NOT EXISTS keeps it safe where the index was created by hand.

Revision ID: e7b2d4f6a8c1
Revises: d5f9b3a7c2e4
Create Date: 2026-10-01 12:00:00.000000

"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "e7b2d4f6a8c1"
down_revision: Union[str, None] = "d5f9b3a7c2e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            op.f("ix_runs_finished_at"),
            "runs",
            ["finished_at"],
            postgresql_concurrently=True,
            if_not_exists=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            op.f("ix_runs_finished_at"),
            table_name="runs",
            postgresql_concurrently=True,
            if_exists=True,
        )
