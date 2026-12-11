"""unique version revisions

Concurrent edits could write the same revision number twice (record_version
read max(revision) then inserted). Renumber any such duplicates, then make
(resource, revision) unique.

Only a history that holds a duplicate is renumbered, ordered by
(revision, id): the rows after the duplicate move up by one.

Revision ID: b78701187e3f
Revises: 3b607a4243be
Create Date: 2026-11-17 21:16:11.818192

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b78701187e3f"
down_revision: Union[str, None] = "3b607a4243be"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = (
    ("connected_network_versions", "connected_network_id"),
    ("credential_versions", "credential_id"),
    ("host_versions", "host_id"),
    ("inventory_versions", "inventory_id"),
    ("play_versions", "play_id"),
    ("project_versions", "project_id"),
    ("role_versions", "role_id"),
)


def upgrade() -> None:
    for table, fk in _TABLES:
        op.execute(
            sa.text(
                f"UPDATE {table} SET revision = ranked.rn "
                f"FROM (SELECT id, ROW_NUMBER() OVER "
                f"(PARTITION BY {fk} ORDER BY revision, id) AS rn FROM {table}) AS ranked "
                f"WHERE {table}.id = ranked.id AND {table}.revision <> ranked.rn "
                # Only histories that hold a duplicate: any other keeps its numbers.
                f"AND {table}.{fk} IN (SELECT {fk} FROM {table} "
                f"GROUP BY {fk}, revision HAVING COUNT(*) > 1)"
            )
        )
        op.create_unique_constraint(f"uq_{table}_revision", table, [fk, "revision"])


def downgrade() -> None:
    for table, _fk in reversed(_TABLES):
        op.drop_constraint(f"uq_{table}_revision", table, type_="unique")
