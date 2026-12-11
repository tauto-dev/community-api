"""Add ui_preferences column to users table

Revision ID: b2d4f6a80c32
Revises: a1c3e5f70b21
Create Date: 2026-09-04

ui_preferences holds per-user interface state that does not warrant its own
table. Today it carries only ``tableColumns`` — a mapping of resource type to
the table columns that user chose to display, e.g.
``{"tableColumns": {"hosts": ["name", "ip"]}}``.

JSONB on Postgres, plain JSON elsewhere so the unit suite can build this schema
on SQLite. The variant is not cosmetic: ``json`` has no equality operator, so
Alembic's server-default comparison fails outright on it and the schema-parity
check cannot run.

NOT NULL with a ``'{}'`` server default so existing rows and any insert that
bypasses the ORM land on an empty object instead of NULL, which every reader
would otherwise have to guard.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "b2d4f6a80c32"
down_revision: str | None = "a1c3e5f70b21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "ui_preferences",
            sa.JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "ui_preferences")
