"""Workflows and approvals: workflow graphs, their runs and node runs.

Also grants the new ``workflows`` and ``approvals`` resources (rwd) to every
existing admin role, as new namespaces get them from root/defaults.py.

Revision ID: 90c8f7942946
Revises: 54ea54096dbb
Create Date: 2026-11-25 21:00:13.508034

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "90c8f7942946"
down_revision: Union[str, None] = "54ea54096dbb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_RESOURCES = ("workflows", "approvals")


def _set_admin_permissions(add: bool) -> None:
    # endpoints is JSONB ({resource: "rwd"}) since c4e527b887ad.
    for resource in _RESOURCES:
        if add:
            op.execute(
                sa.text(
                    "UPDATE roles SET endpoints = endpoints || jsonb_build_object(:r, 'rwd') "
                    "WHERE name = 'admin' AND endpoints IS NOT NULL AND NOT endpoints ? :r"
                ).bindparams(r=resource)
            )
        else:
            op.execute(
                sa.text(
                    "UPDATE roles SET endpoints = endpoints - :r WHERE name = 'admin'"
                ).bindparams(r=resource)
            )


def upgrade() -> None:
    op.create_table(
        "workflows",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=1024), server_default="", nullable=False),
        sa.Column(
            "graph",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("createdBy", sa.String(length=64), nullable=False),
        sa.Column(
            "createdAt", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("updatedBy", sa.String(length=64), nullable=False),
        sa.Column("updatedAt", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("workflows_pkey")),
        sa.UniqueConstraint("name", name=op.f("workflows_name_key")),
    )
    op.create_table(
        "workflow_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("workflow_id", sa.Integer(), nullable=True),
        sa.Column("workflow_name", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column(
            "graph",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("launchedBy", sa.String(length=64), nullable=False),
        sa.Column("message", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "createdAt", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["workflow_id"],
            ["workflows.id"],
            name=op.f("workflow_runs_workflow_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("workflow_runs_pkey")),
        sa.UniqueConstraint("name", name=op.f("workflow_runs_name_key")),
    )
    op.create_index(op.f("ix_workflow_runs_status"), "workflow_runs", ["status"], unique=False)
    op.create_index(
        op.f("ix_workflow_runs_workflow_id"), "workflow_runs", ["workflow_id"], unique=False
    )
    op.create_table(
        "workflow_node_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("workflow_run_id", sa.Integer(), nullable=False),
        sa.Column("node_key", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("run_name", sa.String(length=128), server_default="", nullable=False),
        sa.Column("message", sa.Text(), server_default="", nullable=False),
        sa.Column("decided_by", sa.String(length=64), server_default="", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["workflow_run_id"],
            ["workflow_runs.id"],
            name=op.f("workflow_node_runs_workflow_run_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("workflow_node_runs_pkey")),
        sa.UniqueConstraint(
            "workflow_run_id",
            "node_key",
            name=op.f("workflow_node_runs_workflow_run_id_node_key_key"),
        ),
    )
    op.create_index(
        op.f("ix_workflow_node_runs_run_name"), "workflow_node_runs", ["run_name"], unique=False
    )
    op.create_index(
        op.f("ix_workflow_node_runs_workflow_run_id"),
        "workflow_node_runs",
        ["workflow_run_id"],
        unique=False,
    )
    _set_admin_permissions(add=True)


def downgrade() -> None:
    _set_admin_permissions(add=False)
    op.drop_index(op.f("ix_workflow_node_runs_workflow_run_id"), table_name="workflow_node_runs")
    op.drop_index(op.f("ix_workflow_node_runs_run_name"), table_name="workflow_node_runs")
    op.drop_table("workflow_node_runs")
    op.drop_index(op.f("ix_workflow_runs_workflow_id"), table_name="workflow_runs")
    op.drop_index(op.f("ix_workflow_runs_status"), table_name="workflow_runs")
    op.drop_table("workflow_runs")
    op.drop_table("workflows")
