"""role endpoints as jsonb

Revision ID: c4e527b887ad
Revises: f264ddc6e193
Create Date: 2026-11-17 22:21:00.896974

"""

from typing import Sequence, Union

import json
import pickle  # noqa: S403 — reads this app's own pickles, once

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "c4e527b887ad"
down_revision: Union[str, None] = "f264ddc6e193"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # A pickle cannot be cast in SQL: add a JSONB column, convert row by row in
    # Python, then swap it in. The pickles are this app's own writes (dicts and
    # lists of strings), so unpickling them here is safe.
    bind = op.get_bind()
    op.add_column("roles", sa.Column("endpoints_json", postgresql.JSONB(), nullable=True))
    for row_id, raw in bind.execute(sa.text("SELECT id, endpoints FROM roles")).all():
        value = pickle.loads(raw) if raw is not None else {}
        bind.execute(
            sa.text("UPDATE roles SET endpoints_json = CAST(:value AS JSONB) WHERE id = :id"),
            {"value": json.dumps(value), "id": row_id},
        )
    bind.execute(sa.text("UPDATE roles SET endpoints_json = '{}' WHERE endpoints_json IS NULL"))
    op.drop_column("roles", "endpoints")
    op.alter_column("roles", "endpoints_json", new_column_name="endpoints", nullable=False)


def downgrade() -> None:
    bind = op.get_bind()
    op.add_column("roles", sa.Column("endpoints_pickle", postgresql.BYTEA(), nullable=True))
    for row_id, value in bind.execute(sa.text("SELECT id, endpoints FROM roles")).all():
        bind.execute(
            sa.text("UPDATE roles SET endpoints_pickle = :raw WHERE id = :id"),
            {"raw": pickle.dumps(value if value is not None else {}), "id": row_id},
        )
    op.drop_column("roles", "endpoints")
    op.alter_column("roles", "endpoints_pickle", new_column_name="endpoints", nullable=False)
