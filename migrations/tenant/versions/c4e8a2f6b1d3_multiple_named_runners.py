"""multiple named runners

A workspace can now register several external runners (kubernetes_clusters
rows), each with a unique name and an optional cap on concurrent runs
(max_concurrent_runs, NULL = unlimited). Plays can pin one (plays.runner_id) and runs
record the one they executed on (runs.runner_id, plus runner_name as a
snapshot that survives a rename or delete).

Existing clusters are named ``external-runner`` (suffixed with their id past
the first), and existing "customer" runs are attributed to the cluster that
existed when they ran — at most one did, before this revision.

Revision ID: c4e8a2f6b1d3
Revises: b8d2e6f4a1c7
Create Date: 2026-09-29 10:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c4e8a2f6b1d3"
down_revision: Union[str, None] = "b8d2e6f4a1c7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("kubernetes_clusters", sa.Column("name", sa.String(64), nullable=True))
    op.execute(
        sa.text(
            "UPDATE kubernetes_clusters SET name = CASE WHEN id = (SELECT min(id) FROM "
            "kubernetes_clusters) THEN 'external-runner' ELSE 'external-runner-' || id END"
        )
    )
    op.alter_column("kubernetes_clusters", "name", existing_type=sa.String(64), nullable=False)
    op.create_unique_constraint("kubernetes_clusters_name_key", "kubernetes_clusters", ["name"])
    op.add_column(
        "kubernetes_clusters",
        sa.Column(
            "max_concurrent_runs",
            sa.Integer(),
            nullable=True,
            comment="Most non-terminal runs scheduled here at once; NULL = unlimited",
        ),
    )

    op.add_column("plays", sa.Column("runner_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "plays_runner_id_fkey",
        "plays",
        "kubernetes_clusters",
        ["runner_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("runs", sa.Column("runner_id", sa.Integer(), nullable=True))
    op.add_column("runs", sa.Column("runner_name", sa.String(64), nullable=True))
    op.create_foreign_key(
        "runs_runner_id_fkey",
        "runs",
        "kubernetes_clusters",
        ["runner_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.execute(
        sa.text(
            "UPDATE runs SET runner_id = c.id, runner_name = c.name "
            "FROM (SELECT id, name FROM kubernetes_clusters ORDER BY id LIMIT 1) AS c "
            "WHERE runs.execution_target = 'customer'"
        )
    )


def downgrade() -> None:
    op.drop_constraint("runs_runner_id_fkey", "runs", type_="foreignkey")
    op.drop_column("runs", "runner_name")
    op.drop_column("runs", "runner_id")
    op.drop_constraint("plays_runner_id_fkey", "plays", type_="foreignkey")
    op.drop_column("plays", "runner_id")
    op.drop_column("kubernetes_clusters", "max_concurrent_runs")
    op.drop_constraint("kubernetes_clusters_name_key", "kubernetes_clusters", type_="unique")
    op.drop_column("kubernetes_clusters", "name")
