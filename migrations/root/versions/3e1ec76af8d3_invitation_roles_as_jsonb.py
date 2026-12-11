"""invitation roles as jsonb

Revision ID: 3e1ec76af8d3
Revises: f6400578bb29
Create Date: 2026-11-17 22:21:02.602620

"""

from typing import Sequence, Union

import json
import pickle  # noqa: S403 — reads this app's own pickles, once

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "3e1ec76af8d3"
down_revision: Union[str, None] = "f6400578bb29"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # A pickle cannot be cast in SQL: add a JSONB column, convert row by row in
    # Python, then swap it in. The pickles are this app's own writes (dicts and
    # lists of strings), so unpickling them here is safe.
    bind = op.get_bind()
    op.add_column("invitations", sa.Column("roles_json", postgresql.JSONB(), nullable=True))
    for row_id, raw in bind.execute(sa.text("SELECT id, roles FROM invitations")).all():
        value = pickle.loads(raw) if raw is not None else []
        bind.execute(
            sa.text("UPDATE invitations SET roles_json = CAST(:value AS JSONB) WHERE id = :id"),
            {"value": json.dumps(value), "id": row_id},
        )
    bind.execute(sa.text("UPDATE invitations SET roles_json = '[]' WHERE roles_json IS NULL"))
    op.drop_column("invitations", "roles")
    op.alter_column("invitations", "roles_json", new_column_name="roles", nullable=False)


def downgrade() -> None:
    bind = op.get_bind()
    op.add_column("invitations", sa.Column("roles_pickle", postgresql.BYTEA(), nullable=True))
    for row_id, value in bind.execute(sa.text("SELECT id, roles FROM invitations")).all():
        bind.execute(
            sa.text("UPDATE invitations SET roles_pickle = :raw WHERE id = :id"),
            {"raw": pickle.dumps(value if value is not None else []), "id": row_id},
        )
    op.drop_column("invitations", "roles")
    op.alter_column("invitations", "roles_pickle", new_column_name="roles", nullable=False)
