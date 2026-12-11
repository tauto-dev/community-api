"""Add platform admin flag, account disabling, admin audit log and daily activity

Revision ID: d4a7c2e9f1b3
Revises: c9e1f3a5b7d2
Create Date: 2026-10-01

Foundation for the platform admin console (``admin.wsgi``):

- ``users.is_platform_admin``: operator access, granted only through
  ``admin.cli``. Distinct from any namespace role.
- ``users.disabled_at``: set by an operator to block every sign-in path.
- ``invitations.used_at``: when an invitation was accepted; written by the
  same conditional UPDATE that flips ``used``, so it is NULL on rows accepted
  before this revision.
- ``admin_audit_events``: one row per admin mutation.
- ``user_activity_daily``: one row per user per UTC day with a session token
  issued; source of DAU/MAU and retention KPIs. Not backfillable.

All additive: new nullable columns, a NOT NULL boolean with a server default,
and two new tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "d4a7c2e9f1b3"
down_revision: str | None = "c9e1f3a5b7d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("is_platform_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("users", sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("invitations", sa.Column("used_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "admin_audit_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=128), nullable=False),
        sa.Column("actor_label", sa.String(length=128), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("details", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name="admin_audit_events_actor_user_id_fkey",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="admin_audit_events_pkey"),
    )
    op.create_index(
        "ix_admin_audit_events_created_at_id", "admin_audit_events", ["created_at", "id"]
    )
    op.create_index(
        "ix_admin_audit_events_target", "admin_audit_events", ["target_type", "target_id"]
    )
    op.create_index("ix_admin_audit_events_actor_user_id", "admin_audit_events", ["actor_user_id"])

    op.create_table(
        "user_activity_daily",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="user_activity_daily_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "day", name="user_activity_daily_pkey"),
    )
    op.create_index("ix_user_activity_daily_day", "user_activity_daily", ["day"])


def downgrade() -> None:
    op.drop_index("ix_user_activity_daily_day", table_name="user_activity_daily")
    op.drop_table("user_activity_daily")
    op.drop_index("ix_admin_audit_events_actor_user_id", table_name="admin_audit_events")
    op.drop_index("ix_admin_audit_events_target", table_name="admin_audit_events")
    op.drop_index("ix_admin_audit_events_created_at_id", table_name="admin_audit_events")
    op.drop_table("admin_audit_events")
    op.drop_column("invitations", "used_at")
    op.drop_column("users", "disabled_at")
    op.drop_column("users", "is_platform_admin")
