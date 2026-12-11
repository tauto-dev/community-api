"""Make password nullable; NULL means no local password (OAuth/SCIM/OTP-only users)

Revision ID: e2f3a4b5c6d7
Revises: d1e2f3a4b5c6
Create Date: 2026-05-25

Replaces the `has_local_password` boolean column approach with the simpler,
industry-standard pattern: `password IS NULL` = no local credential.

Changes:
- `users.password` becomes nullable (NULL = no local password).
- Existing OAuth/SCIM users (oauth_provider IS NOT NULL) have their password
  set to NULL, removing the sentinel hash that was stored there.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e2f3a4b5c6d7"
down_revision: str | None = "d1e2f3a4b5c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Make the column nullable
    op.alter_column("users", "password", nullable=True)

    # Clear sentinel hashes from OAuth/SCIM users — they have no real password
    op.execute("UPDATE users SET password = NULL WHERE oauth_provider IS NOT NULL")


def downgrade() -> None:
    # Restore a dummy hash for previously-NULL rows so NOT NULL constraint holds
    op.execute(
        "UPDATE users SET password = '$2b$12$placeholder_for_rollback_only_xxxxxxxxxxxxxxxxxxxxxx' "
        "WHERE password IS NULL"
    )
    op.alter_column("users", "password", nullable=False)
