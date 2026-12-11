"""add notification targets

Creates notification_targets (+ the play link table) and grants
``notifications: rwd`` to every existing admin role, as new namespaces get
from ``root/defaults.py``.

Revision ID: a8b4d6f2c917
Revises: f7a2c4e6b815
Create Date: 2026-11-02 00:00:00.000000

"""

import pickle
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8b4d6f2c917"
down_revision: str | None = "f7a2c4e6b815"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RESOURCE = "notifications"


def _admin_roles(conn):
    return conn.execute(
        sa.text("SELECT id, endpoints FROM roles WHERE name = 'admin' AND endpoints IS NOT NULL")
    ).fetchall()


def _set_admin_permission(add: bool) -> None:
    conn = op.get_bind()
    for row in _admin_roles(conn):
        try:
            data = pickle.loads(bytes(row.endpoints))  # noqa: S301 — our own column
        except Exception:
            continue
        if not isinstance(data, dict) or (_RESOURCE in data) == add:
            continue
        if add:
            data[_RESOURCE] = "rwd"
        else:
            data.pop(_RESOURCE, None)
        conn.execute(
            sa.text("UPDATE roles SET endpoints = :ep WHERE id = :id"),
            {"ep": pickle.dumps(data, protocol=pickle.HIGHEST_PROTOCOL), "id": row.id},
        )


def upgrade() -> None:
    op.create_table(
        "notification_targets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("url", sa.Text(), server_default="", nullable=False),
        sa.Column("secret", sa.String(length=512), server_default="", nullable=False),
        sa.Column("emails", sa.String(length=1024), server_default="", nullable=False),
        sa.Column("events", sa.String(length=64), server_default="failed", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("createdBy", sa.String(length=64), nullable=False),
        sa.Column(
            "createdAt", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("updatedBy", sa.String(length=64), nullable=False),
        sa.Column("updatedAt", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "notification_target_plays",
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("play_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["play_id"], ["plays.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_id"], ["notification_targets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("target_id", "play_id"),
    )
    _set_admin_permission(add=True)


def downgrade() -> None:
    _set_admin_permission(add=False)
    op.drop_table("notification_target_plays")
    op.drop_table("notification_targets")
