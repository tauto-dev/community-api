"""add host_facts table

Revision ID: 71e20dbf60cf
Revises: b7c419d2ef03
Create Date: 2026-09-03 22:29:01.850421

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "71e20dbf60cf"
down_revision: Union[str, None] = "b7c419d2ef03"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "host_facts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("host_name", sa.String(length=64), nullable=False),
        sa.Column("host_id", sa.Integer(), nullable=True),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("os_name", sa.String(length=64), nullable=True),
        sa.Column("os_version", sa.String(length=32), nullable=True),
        sa.Column("os_family", sa.String(length=32), nullable=True),
        sa.Column("kernel", sa.String(length=128), nullable=True),
        sa.Column("arch", sa.String(length=32), nullable=True),
        sa.Column("uptime_seconds", sa.Integer(), nullable=True),
        sa.Column("tailscale_ip", sa.String(length=45), nullable=True),
        sa.Column("eol_status", sa.String(length=16), nullable=True),
        sa.Column("eol_date", sa.Date(), nullable=True),
        sa.Column("last_run_id", sa.Integer(), nullable=True),
        sa.Column("last_run_name", sa.String(length=64), nullable=False),
        sa.Column(
            "gathered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updatedAt", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["host_id"],
            ["hosts.id"],
            name=op.f("host_facts_host_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["last_run_id"],
            ["runs.id"],
            name=op.f("host_facts_last_run_id_fkey"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("host_facts_pkey")),
        sa.UniqueConstraint("host_name", name=op.f("host_facts_host_name_key")),
    )


def downgrade() -> None:
    op.drop_table("host_facts")
