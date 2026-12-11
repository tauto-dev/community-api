"""Play survey: typed launch questions whose answers become extra vars.

Revision ID: 54ea54096dbb
Revises: b7d9f1a3c5e2
Create Date: 2026-11-25 00:30:27.255988

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "54ea54096dbb"
down_revision: Union[str, None] = "b7d9f1a3c5e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "plays",
        sa.Column(
            "survey",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            server_default="[]",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("plays", "survey")
