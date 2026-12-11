"""add namespace lifecycle columns

Adds the derived-state block used by the namespace reaper: a namespace whose
last member unbound is marked ``orphaned_at``, billing closes it and stamps
``billing_closed_at``/``purge_after``, and the retention window is survivable via
a single-use restore token.

Autogenerate also proposed a large amount of pre-existing drift on this database
(naive→aware timestamp conversions on ``api_tokens``/``invitations``/``users``,
plus unnamed unique constraints and foreign keys). That drift is deliberately
NOT included: it is unrelated to this change, and unnamed constraints cannot be
dropped again on downgrade. It should be reconciled on its own revision.

Revision ID: 14b553dc696f
Revises: h5c6d7e8f9a0
Create Date: 2026-08-06 11:50:24.011561

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "14b553dc696f"
down_revision: str | None = "h5c6d7e8f9a0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("namespaces", sa.Column("orphaned_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("namespaces", sa.Column("orphan_reason", sa.String(length=16), nullable=True))
    op.add_column(
        "namespaces", sa.Column("billing_closed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("namespaces", sa.Column("purge_after", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "namespaces", sa.Column("restore_token_hash", sa.String(length=64), nullable=True)
    )
    op.add_column("namespaces", sa.Column("restore_email", sa.String(length=128), nullable=True))


def downgrade() -> None:
    op.drop_column("namespaces", "restore_email")
    op.drop_column("namespaces", "restore_token_hash")
    op.drop_column("namespaces", "purge_after")
    op.drop_column("namespaces", "billing_closed_at")
    op.drop_column("namespaces", "orphan_reason")
    op.drop_column("namespaces", "orphaned_at")
