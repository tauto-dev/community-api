"""Inbound webhooks (GitHub/GitLab push starts a play or workflow) and the
provisioning callback key on plays.

Revision ID: 731aa9d1a612
Revises: 90c8f7942946
Create Date: 2026-11-25 21:14:34.175026

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "731aa9d1a612"
down_revision: Union[str, None] = "90c8f7942946"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "inbound_webhooks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("hook_id", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("secret", sa.String(length=512), nullable=False),
        sa.Column("play_id", sa.Integer(), nullable=True),
        sa.Column("workflow_id", sa.Integer(), nullable=True),
        sa.Column("branch", sa.String(length=255), server_default="*", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("last_delivery_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(length=32), server_default="", nullable=False),
        sa.Column("last_error", sa.String(length=512), server_default="", nullable=False),
        sa.Column("createdBy", sa.String(length=64), nullable=False),
        sa.Column(
            "createdAt", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("updatedBy", sa.String(length=64), nullable=False),
        sa.Column("updatedAt", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["play_id"],
            ["plays.id"],
            name=op.f("inbound_webhooks_play_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workflow_id"],
            ["workflows.id"],
            name=op.f("inbound_webhooks_workflow_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("inbound_webhooks_pkey")),
        sa.UniqueConstraint("hook_id", name=op.f("inbound_webhooks_hook_id_key")),
        sa.UniqueConstraint("name", name=op.f("inbound_webhooks_name_key")),
    )
    op.create_index(
        op.f("ix_inbound_webhooks_play_id"), "inbound_webhooks", ["play_id"], unique=False
    )
    op.create_index(
        op.f("ix_inbound_webhooks_workflow_id"), "inbound_webhooks", ["workflow_id"], unique=False
    )
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("webhook_id", sa.Integer(), nullable=False),
        sa.Column("delivery_id", sa.String(length=128), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["webhook_id"],
            ["inbound_webhooks.id"],
            name=op.f("webhook_deliveries_webhook_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("webhook_deliveries_pkey")),
        sa.UniqueConstraint(
            "webhook_id", "delivery_id", name=op.f("webhook_deliveries_webhook_id_delivery_id_key")
        ),
    )
    op.create_index(
        op.f("ix_webhook_deliveries_received_at"),
        "webhook_deliveries",
        ["received_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_webhook_deliveries_webhook_id"), "webhook_deliveries", ["webhook_id"], unique=False
    )
    op.add_column(
        "plays",
        sa.Column("host_config_key", sa.String(length=512), server_default="", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("plays", "host_config_key")
    op.drop_index(op.f("ix_webhook_deliveries_webhook_id"), table_name="webhook_deliveries")
    op.drop_index(op.f("ix_webhook_deliveries_received_at"), table_name="webhook_deliveries")
    op.drop_table("webhook_deliveries")
    op.drop_index(op.f("ix_inbound_webhooks_workflow_id"), table_name="inbound_webhooks")
    op.drop_index(op.f("ix_inbound_webhooks_play_id"), table_name="inbound_webhooks")
    op.drop_table("inbound_webhooks")
