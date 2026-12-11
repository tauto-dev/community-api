"""add vpn_cleanup_token to runs

Revision ID: 36a7be158cbf
Revises: 733dbf21ce8c
Create Date: 2026-08-13 17:13:04.497812

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "36a7be158cbf"
down_revision: Union[str, None] = "733dbf21ce8c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("vpn_cleanup_token", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "vpn_cleanup_token")
