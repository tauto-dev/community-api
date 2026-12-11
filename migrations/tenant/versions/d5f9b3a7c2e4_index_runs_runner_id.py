"""index runs.runner_id

Every run submission counts each runner's unfinished runs, and deleting a
runner both checks for active runs and nulls runs.runner_id (ON DELETE SET
NULL). Postgres does not index foreign keys, so without this each of those
scanned the whole runs table.

Revision ID: d5f9b3a7c2e4
Revises: c4e8a2f6b1d3
Create Date: 2026-09-30 20:00:00.000000

"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "d5f9b3a7c2e4"
down_revision: Union[str, None] = "c4e8a2f6b1d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(op.f("ix_runs_runner_id"), "runs", ["runner_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_runs_runner_id"), table_name="runs")
