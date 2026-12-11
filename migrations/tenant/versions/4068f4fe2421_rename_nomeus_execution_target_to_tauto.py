"""rename the nomeus managed-cluster target to tauto

Revision ID: 4068f4fe2421
Revises: e7b2d4f6a8c1
Create Date: 2026-10-15 12:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "4068f4fe2421"
down_revision: str | None = "e7b2d4f6a8c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


COMMENT = "When False, jobs fall back to the {} app cluster"


def _swap(old: str, new: str, old_app: str, new_app: str) -> None:
    op.execute(f"UPDATE runs SET execution_target = '{new}' WHERE execution_target = '{old}'")
    op.execute(f"UPDATE plays SET run_on = '{new}' WHERE run_on = '{old}'")
    op.alter_column(
        "kubernetes_clusters",
        "enabled",
        comment=COMMENT.format(new_app),
        existing_comment=COMMENT.format(old_app),
    )


def upgrade() -> None:
    _swap("nomeus", "tauto", "Nomeus", "Tauto")


def downgrade() -> None:
    _swap("tauto", "nomeus", "Tauto", "Nomeus")
