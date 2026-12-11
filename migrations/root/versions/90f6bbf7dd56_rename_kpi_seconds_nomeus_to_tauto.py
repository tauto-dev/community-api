"""rename kpi_namespace_daily.seconds_nomeus to seconds_tauto

Revision ID: 90f6bbf7dd56
Revises: 8604a98ea0a2
Create Date: 2026-10-15 12:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "90f6bbf7dd56"
down_revision: str | None = "8604a98ea0a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("kpi_namespace_daily", "seconds_nomeus", new_column_name="seconds_tauto")


def downgrade() -> None:
    op.alter_column("kpi_namespace_daily", "seconds_tauto", new_column_name="seconds_nomeus")
