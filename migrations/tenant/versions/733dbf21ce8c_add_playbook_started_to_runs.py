"""add playbook_started to runs

Revision ID: 733dbf21ce8c
Revises: e2543dd9abcd
Create Date: 2026-07-31 09:58:21.483934

Autogenerate also picked up unrelated pre-existing drift (server_default and
TIMESTAMP/DATETIME differences on connected_networks and sso_connections, plus
destructive constraint changes). That drift is not what this change is about and
was stripped — this revision does one thing, matching e2543dd9abcd.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "733dbf21ce8c"
down_revision: Union[str, None] = "e2543dd9abcd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Nullable with no server_default on purpose: existing rows stay NULL
    # ("unknown"), which billing treats as billable, so this cannot
    # retroactively change what any historical run was charged.
    op.add_column("runs", sa.Column("playbook_started", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "playbook_started")
