"""api tokens: runs write where plays write

Launching a play now needs ``runs: write`` instead of ``plays: write``; tokens
that could launch keep that right.

Revision ID: a7d9c1e3f5b8
Revises: 3e1ec76af8d3
Create Date: 2026-11-21 00:00:00.000000

"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7d9c1e3f5b8"
down_revision: str | None = "3e1ec76af8d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    for token_id, permissions in bind.execute(sa.text("SELECT id, permissions FROM api_tokens")):
        if isinstance(permissions, str):
            permissions = json.loads(permissions)
        permissions = dict(permissions or {})
        if "write" in permissions.get("plays", []) and "write" not in permissions.get("runs", []):
            permissions["runs"] = [*permissions.get("runs", []), "write"]
            bind.execute(
                sa.text("UPDATE api_tokens SET permissions = CAST(:p AS JSON) WHERE id = :id"),
                {"p": json.dumps(permissions), "id": token_id},
            )


def downgrade() -> None:
    # The runs write granted on upgrade is kept: it cannot be told from one set by hand.
    pass
