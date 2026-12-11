"""backfill execution target and timing

Revision ID: ee3047e2f155
Revises: 2242f0325563
Create Date: 2026-04-27 12:08:46.499264

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "ee3047e2f155"
down_revision: str | None = "2242f0325563"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # All historical runs were executed on Nomeus infrastructure
    op.execute("UPDATE runs SET execution_target = 'nomeus' WHERE execution_target IS NULL")
    # Use runnedAt as started_at for historical runs that don't have it
    op.execute('UPDATE runs SET started_at = "runnedAt" WHERE started_at IS NULL')


def downgrade() -> None:
    # Revert backfilled values to NULL
    op.execute("UPDATE runs SET execution_target = NULL WHERE execution_target = 'nomeus'")
    op.execute("UPDATE runs SET started_at = NULL")
