"""align schema with models

The last differences between the tenant models and what this chain builds,
after the models were brought in line with the chain's own names and defaults:

* ``sso_connections.scim_token`` is commented "Fernet-encrypted", but the code
  stores a SHA-256 hash of the token (see ``shared.models.SSOConnection``).
* ``role_versions.changed_at``, ``roles.name`` and ``roles.endpoints`` are
  NOT NULL in the models but nullable here. Backfilled before constraining so
  a legacy NULL cannot abort the upgrade: ``now()`` for the timestamp, a unique
  ``role-<id>`` for a nameless role, an empty permission map for endpoints.

Revision ID: b8d2e6f4a1c7
Revises: a7c3f1d2b9e4
Create Date: 2026-09-25 17:20:00.000000

"""

import pickle
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b8d2e6f4a1c7"
down_revision: Union[str, None] = "a7c3f1d2b9e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SCIM_TOKEN_OLD = "Fernet-encrypted SCIM bearer token"
_SCIM_TOKEN_NEW = "SHA-256 hash of the SCIM bearer token"


def upgrade() -> None:
    op.alter_column(
        "sso_connections",
        "scim_token",
        existing_type=sa.Text(),
        existing_nullable=True,
        comment=_SCIM_TOKEN_NEW,
        existing_comment=_SCIM_TOKEN_OLD,
    )

    op.execute(
        sa.text('UPDATE "role_versions" SET "changed_at" = now() WHERE "changed_at" IS NULL')
    )
    op.alter_column(
        "role_versions",
        "changed_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
    )

    op.execute(sa.text('UPDATE "roles" SET "name" = \'role-\' || id WHERE "name" IS NULL'))
    # PickleType's own encoding of {} (it pickles with the highest protocol).
    op.get_bind().execute(
        sa.text('UPDATE "roles" SET "endpoints" = :empty WHERE "endpoints" IS NULL'),
        {"empty": pickle.dumps({}, protocol=pickle.HIGHEST_PROTOCOL)},
    )
    op.alter_column("roles", "name", existing_type=sa.String(64), nullable=False)
    op.alter_column("roles", "endpoints", existing_type=sa.LargeBinary(), nullable=False)


def downgrade() -> None:
    op.alter_column("roles", "endpoints", existing_type=sa.LargeBinary(), nullable=True)
    op.alter_column("roles", "name", existing_type=sa.String(64), nullable=True)
    op.alter_column(
        "role_versions",
        "changed_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=True,
    )
    op.alter_column(
        "sso_connections",
        "scim_token",
        existing_type=sa.Text(),
        existing_nullable=True,
        comment=_SCIM_TOKEN_OLD,
        existing_comment=_SCIM_TOKEN_NEW,
    )
