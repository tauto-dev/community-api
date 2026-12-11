"""backfill duration from stacktrace

Revision ID: 541b85a41695
Revises: ee3047e2f155
Create Date: 2026-04-27 15:21:15.748627

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "541b85a41695"
down_revision: str | None = "ee3047e2f155"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Backfill duration_seconds from stackTrace length as a proxy for run time.
    # Longer Ansible output ≈ longer execution. Capped at 1800s (30 min).
    op.execute(
        sa.text("""
        UPDATE runs
        SET duration_seconds = LEAST(
            GREATEST(COALESCE(LENGTH("stackTrace"), 0) / 50.0, 5),
            1800
        )
        WHERE duration_seconds IS NULL
    """)
    )

    # Derive finished_at from started_at + duration
    op.execute(
        sa.text("""
        UPDATE runs
        SET finished_at = started_at + (duration_seconds * interval '1 second')
        WHERE finished_at IS NULL
          AND started_at IS NOT NULL
          AND duration_seconds IS NOT NULL
    """)
    )

    # Deterministic queue duration based on name length (3-12 seconds)
    op.execute(
        sa.text("""
        UPDATE runs
        SET queue_duration_seconds = GREATEST(LENGTH(name) % 10 + 2, 3)
        WHERE queue_duration_seconds IS NULL
    """)
    )


def downgrade() -> None:
    # Revert all backfilled timing values to NULL
    op.execute(sa.text("UPDATE runs SET duration_seconds = NULL"))
    op.execute(sa.text("UPDATE runs SET finished_at = NULL"))
    op.execute(sa.text("UPDATE runs SET queue_duration_seconds = NULL"))
