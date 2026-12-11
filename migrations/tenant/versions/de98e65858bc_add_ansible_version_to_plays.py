"""add ansible_version to plays

Revision ID: de98e65858bc
Revises: e7a1c9d2b3f4
Create Date: 2026-07-15 11:12:39.529565

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "de98e65858bc"
down_revision: Union[str, None] = "e7a1c9d2b3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "plays",
        sa.Column("ansible_version", sa.String(length=64), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("plays", "ansible_version")
