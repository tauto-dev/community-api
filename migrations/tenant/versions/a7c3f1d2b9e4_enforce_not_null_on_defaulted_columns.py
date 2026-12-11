"""enforce not null on defaulted columns

The ORM declares these columns non-nullable with a default (``Mapped[str] =
mapped_column(..., default="")`` and friends), but the migration chain created
them nullable, so rows written outside the ORM — or before a default existed —
hold NULL. The API then has to paper over NULLs it should never see.

Backfill each NULL with the model's own default, then make the database
enforce what the model already promises. Idempotent: the UPDATE only touches
NULLs and SET NOT NULL is a no-op on a column that already has it.

Deliberately left out: ``roles.name`` (there is no correct name to invent for a
nameless role) and ``roles.endpoints`` (a pickled blob with no SQL literal).

Revision ID: a7c3f1d2b9e4
Revises: 5eeb7b10921f
Create Date: 2026-09-25 15:10:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a7c3f1d2b9e4"
down_revision: Union[str, None] = "5eeb7b10921f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TEXT = "''"

# table -> {column: SQL literal of the ORM default}
COLUMNS: dict[str, dict[str, str]] = {
    "credentials": {
        "username": _TEXT,
        "description": _TEXT,
        "password": _TEXT,
        "root_password": _TEXT,
        "key": _TEXT,
        "token": _TEXT,
        "createdBy": _TEXT,
        "updatedBy": _TEXT,
    },
    "hosts": {
        "description": _TEXT,
        "hostname": _TEXT,
        "ip": _TEXT,
        "createdBy": _TEXT,
        "updatedBy": _TEXT,
    },
    "inventories": {
        "description": _TEXT,
        "createdBy": _TEXT,
        "updatedBy": _TEXT,
    },
    "plays": {
        "description": _TEXT,
        "environment": _TEXT,
        "verbosity": "0",
        "check_mode": "false",
        "diff_mode": "false",
        "tags": _TEXT,
        "skip_tags": _TEXT,
        "limit": _TEXT,
        "forks": "5",
        "become": "false",
        "connection_timeout": "30",
        "createdBy": _TEXT,
        "updatedBy": _TEXT,
    },
    "projects": {
        "description": _TEXT,
        "url": _TEXT,
        "branch": _TEXT,
        "path": _TEXT,
        "status": _TEXT,
        "createdBy": _TEXT,
        "updatedBy": _TEXT,
    },
    "roles": {
        "description": _TEXT,
        "createdBy": _TEXT,
        "updatedBy": _TEXT,
    },
    "runs": {
        "status": _TEXT,
        "stackTrace": _TEXT,
        "runnedBy": _TEXT,
    },
}


def upgrade() -> None:
    for table, columns in COLUMNS.items():
        for column, default in columns.items():
            op.execute(
                sa.text(f'UPDATE "{table}" SET "{column}" = {default} WHERE "{column}" IS NULL')
            )
            op.execute(sa.text(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" SET NOT NULL'))


def downgrade() -> None:
    for table, columns in COLUMNS.items():
        for column in columns:
            op.execute(sa.text(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" DROP NOT NULL'))
