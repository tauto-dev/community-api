"""audit and run search indexes

- audit_events: (actor, at) and (resource_type, at) replace the single-column
  actor and resource_type indexes. The audit page filters by one of them and
  sorts newest first, so the composite serves both the filter and the order.
- runs.name: a trigram GIN index for the runs list's ILIKE '%term%' search,
  which a btree cannot serve. pg_trgm is a trusted extension (Postgres 13+),
  so the database owner can create it without superuser.

Built CONCURRENTLY outside the migration transaction, like e7b2d4f6a8c1, so
auto-migration does not block writes to busy tables. The new audit indexes
are built before the old ones go, so the page is never left without one.

Revision ID: f264ddc6e193
Revises: b78701187e3f
Create Date: 2026-11-17 21:18:17.821259

"""

from typing import Any, Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "f264ddc6e193"
down_revision: Union[str, None] = "b78701187e3f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CONCURRENT: dict[str, Any] = {"postgresql_concurrently": True}


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_audit_events_actor_at",
            "audit_events",
            ["actor", "at"],
            if_not_exists=True,
            **_CONCURRENT,
        )
        op.create_index(
            "ix_audit_events_resource_type_at",
            "audit_events",
            ["resource_type", "at"],
            if_not_exists=True,
            **_CONCURRENT,
        )
        op.create_index(
            "ix_runs_name_trgm",
            "runs",
            ["name"],
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
            if_not_exists=True,
            **_CONCURRENT,
        )
        op.drop_index(
            op.f("ix_audit_events_actor"),
            table_name="audit_events",
            if_exists=True,
            **_CONCURRENT,
        )
        op.drop_index(
            op.f("ix_audit_events_resource_type"),
            table_name="audit_events",
            if_exists=True,
            **_CONCURRENT,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            op.f("ix_audit_events_resource_type"),
            "audit_events",
            ["resource_type"],
            if_not_exists=True,
            **_CONCURRENT,
        )
        op.create_index(
            op.f("ix_audit_events_actor"),
            "audit_events",
            ["actor"],
            if_not_exists=True,
            **_CONCURRENT,
        )
        op.drop_index("ix_runs_name_trgm", table_name="runs", if_exists=True, **_CONCURRENT)
        op.drop_index(
            "ix_audit_events_resource_type_at",
            table_name="audit_events",
            if_exists=True,
            **_CONCURRENT,
        )
        op.drop_index(
            "ix_audit_events_actor_at",
            table_name="audit_events",
            if_exists=True,
            **_CONCURRENT,
        )
    # pg_trgm is left installed: other objects may have come to depend on it.
