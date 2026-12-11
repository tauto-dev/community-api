"""add playbook_duration_seconds to runs

Revision ID: e2543dd9abcd
Revises: de98e65858bc
Create Date: 2026-07-23 00:01:03.395631

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "e2543dd9abcd"
down_revision: Union[str, None] = "de98e65858bc"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("playbook_duration_seconds", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "playbook_duration_seconds")
