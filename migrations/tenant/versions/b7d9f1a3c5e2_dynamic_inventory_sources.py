"""dynamic inventory sources

Cloud credential types (aws, azure, gcp, vmware) with their non-secret
settings in ``credentials.inputs``; ``inventory_sources`` (one cloud inventory
plugin per inventory, synced into a JSON snapshot); ``runs.kind`` and
``runs.inventory_source_id`` for sync jobs.

Revision ID: b7d9f1a3c5e2
Revises: a3c5e7f9b104
Create Date: 2026-11-23 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "b7d9f1a3c5e2"
down_revision: str | None = "a3c5e7f9b104"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

inventory_plugin = postgresql.ENUM(
    "aws_ec2",
    "azure_rm",
    "gcp_compute",
    "vmware_vm_inventory",
    name="inventoryplugin",
    create_type=False,
)


def upgrade() -> None:
    # The new values are not used in this transaction, so ADD VALUE may run in it.
    for value in ("aws", "azure", "gcp", "vmware"):
        op.execute(sa.text(f"ALTER TYPE credentialtype ADD VALUE IF NOT EXISTS '{value}'"))
    op.add_column(
        "credentials",
        sa.Column(
            "inputs",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
    )

    inventory_plugin.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "inventory_sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("inventory_id", sa.Integer(), nullable=False),
        sa.Column("plugin", inventory_plugin, nullable=False),
        sa.Column("config", sa.Text(), server_default="", nullable=False),
        sa.Column("credential_id", sa.Integer(), nullable=True),
        sa.Column("host_credential_id", sa.Integer(), nullable=True),
        sa.Column("connected_network_id", sa.Integer(), nullable=True),
        sa.Column("cron", sa.String(length=128), server_default="", nullable=False),
        sa.Column("timezone", sa.String(length=64), server_default="UTC", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("next_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("snapshot", sa.Text(), server_default="", nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("host_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_sync_run_name", sa.String(length=128), server_default="", nullable=False),
        sa.Column("last_error", sa.String(length=1024), server_default="", nullable=False),
        sa.Column("createdBy", sa.String(length=64), nullable=False),
        sa.Column(
            "createdAt", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("updatedBy", sa.String(length=64), nullable=False),
        sa.Column("updatedAt", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["inventory_id"], ["inventories.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["credential_id"], ["credentials.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["host_credential_id"], ["credentials.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["connected_network_id"], ["connected_networks.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("inventory_id"),
    )
    op.create_index(
        op.f("ix_inventory_sources_next_sync_at"), "inventory_sources", ["next_sync_at"]
    )

    op.add_column(
        "runs", sa.Column("kind", sa.String(length=16), server_default="play", nullable=False)
    )
    op.add_column("runs", sa.Column("inventory_source_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_runs_inventory_source_id",
        "runs",
        "inventory_sources",
        ["inventory_source_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_runs_inventory_source_id"), "runs", ["inventory_source_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_runs_inventory_source_id"), table_name="runs")
    op.drop_constraint("fk_runs_inventory_source_id", "runs", type_="foreignkey")
    op.drop_column("runs", "inventory_source_id")
    op.drop_column("runs", "kind")
    op.drop_index(op.f("ix_inventory_sources_next_sync_at"), table_name="inventory_sources")
    op.drop_table("inventory_sources")
    inventory_plugin.drop(op.get_bind(), checkfirst=True)
    op.drop_column("credentials", "inputs")
    # PostgreSQL cannot drop an enum value; the cloud types stay in credentialtype, unused.
