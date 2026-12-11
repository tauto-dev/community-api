"""Add trigram indexes for admin console search

Revision ID: f6c9e1a3b5d7
Revises: e5b8d3f0a2c4
Create Date: 2026-10-05

Admin console search runs ``ILIKE '%term%'`` on these columns, which scanned
the whole table. GIN trigram indexes (``pg_trgm``) serve it.

Built CONCURRENTLY outside the migration transaction, so the tables stay
writable during the build. ``pg_trgm`` is a trusted extension (PostgreSQL 13+):
the database owner can create it. Where it cannot be created, the indexes are
skipped with a warning and search keeps working, unindexed.
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f6c9e1a3b5d7"
down_revision: str | None = "e5b8d3f0a2c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger(__name__)

INDEXES = {
    "ix_users_email_trgm": ("users", "email"),
    "ix_users_name_trgm": ("users", "name"),
    "ix_namespaces_name_trgm": ("namespaces", "name"),
}


def _has_trgm(bind) -> bool:
    try:
        bind.execute(sa.text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    except sa.exc.DBAPIError as e:
        log.warning("pg_trgm unavailable (%s): search indexes skipped", e.orig)
    return bool(
        bind.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")).scalar()
    )


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    with op.get_context().autocommit_block():
        if not _has_trgm(op.get_bind()):
            return
        for name, (table, column) in INDEXES.items():
            op.create_index(
                name,
                table,
                [column],
                postgresql_using="gin",
                postgresql_ops={column: "gin_trgm_ops"},
                postgresql_concurrently=True,
                if_not_exists=True,
            )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    with op.get_context().autocommit_block():
        for name, (table, _column) in INDEXES.items():
            op.drop_index(name, table_name=table, postgresql_concurrently=True, if_exists=True)
