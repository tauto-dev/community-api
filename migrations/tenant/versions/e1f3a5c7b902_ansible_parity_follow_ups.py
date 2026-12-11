"""ansible parity follow-ups

Launch locks on plays, several vault credentials per play, Galaxy credentials
on projects, notification delivery status, and launching a play moving to the
``runs`` permission (roles that could launch keep that right).

Revision ID: e1f3a5c7b902
Revises: dd0a6e3621f5
Create Date: 2026-11-21 00:00:00.000000

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "e1f3a5c7b902"
down_revision: str | None = "dd0a6e3621f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FLAGS = "rwd"


def _with_write(flags: str) -> str:
    return "".join(ch for ch in _FLAGS if ch in set(flags) | {"w"})


def upgrade() -> None:
    # PostgreSQL 12+ allows this in a transaction; the value is not used below.
    op.execute(sa.text("ALTER TYPE credentialtype ADD VALUE IF NOT EXISTS 'galaxy'"))
    op.add_column(
        "credentials", sa.Column("url", sa.String(length=512), server_default="", nullable=False)
    )
    op.add_column("projects", sa.Column("galaxy_credential_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_projects_galaxy_credential_id",
        "projects",
        "credentials",
        ["galaxy_credential_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column(
        "plays",
        sa.Column(
            "locked_launch_options",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
    )

    op.create_table(
        "play_vault_credentials",
        sa.Column("play_id", sa.Integer(), nullable=False),
        sa.Column("credential_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["credential_id"], ["credentials.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["play_id"], ["plays.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("play_id", "credential_id"),
    )
    op.execute(
        sa.text(
            "INSERT INTO play_vault_credentials (play_id, credential_id) "
            "SELECT id, vault_credential_id FROM plays WHERE vault_credential_id IS NOT NULL"
        )
    )
    op.drop_constraint("fk_plays_vault_credential_id", "plays", type_="foreignkey")
    op.drop_column("plays", "vault_credential_id")

    op.add_column(
        "notification_targets", sa.Column("last_status", sa.String(length=16), nullable=True)
    )
    op.add_column(
        "notification_targets",
        sa.Column("last_error", sa.String(length=512), server_default="", nullable=False),
    )
    op.add_column(
        "notification_targets",
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Launching a play now needs runs:w instead of plays:w.
    bind = op.get_bind()
    for role_id, endpoints in bind.execute(sa.text("SELECT id, endpoints FROM roles")):
        endpoints = dict(endpoints or {})
        if "w" in endpoints.get("plays", "") and "w" not in endpoints.get("runs", ""):
            endpoints["runs"] = _with_write(endpoints.get("runs", ""))
            bind.execute(
                sa.text("UPDATE roles SET endpoints = CAST(:e AS JSONB) WHERE id = :id"),
                {"e": json.dumps(endpoints), "id": role_id},
            )


def downgrade() -> None:
    # The runs:w granted on upgrade is kept: it cannot be told from one set by hand.
    op.drop_column("notification_targets", "last_attempt_at")
    op.drop_column("notification_targets", "last_error")
    op.drop_column("notification_targets", "last_status")

    op.add_column("plays", sa.Column("vault_credential_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_plays_vault_credential_id",
        "plays",
        "credentials",
        ["vault_credential_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # A play with several vault credentials keeps one of them.
    op.execute(
        sa.text(
            "UPDATE plays SET vault_credential_id = ("
            "SELECT MIN(credential_id) FROM play_vault_credentials p WHERE p.play_id = plays.id)"
        )
    )
    op.drop_table("play_vault_credentials")
    op.drop_column("plays", "locked_launch_options")

    op.drop_constraint("fk_projects_galaxy_credential_id", "projects", type_="foreignkey")
    op.drop_column("projects", "galaxy_credential_id")
    op.drop_column("credentials", "url")
    # PostgreSQL cannot drop an enum value; 'galaxy' stays in credentialtype, unused.
