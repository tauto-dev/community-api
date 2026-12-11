"""widen hosts.ip for ipv6

Revision ID: f4a1c2b3d5e6
Revises: 71e20dbf60cf
Create Date: 2026-09-06 00:00:00.000000

hosts.ip was String(15) — IPv4 only. Widen to String(45) so IPv6 (including
the longest IPv4-mapped form ::ffff:255.255.255.255) fits. Matches the
existing String(45) used for host_facts.tailscale_ip. VARCHAR length increase
is a metadata-only change on PostgreSQL: no table rewrite, no lock beyond a
brief ACCESS EXCLUSIVE.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "f4a1c2b3d5e6"
down_revision: Union[str, None] = "71e20dbf60cf"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "hosts",
        "ip",
        existing_type=sa.String(length=15),
        type_=sa.String(length=45),
        existing_nullable=True,
    )


def downgrade() -> None:
    # Truncate any value that no longer fits before narrowing, so the type
    # change cannot fail on existing IPv6 rows.
    op.execute("UPDATE hosts SET ip = left(ip, 15) WHERE length(ip) > 15")
    op.alter_column(
        "hosts",
        "ip",
        existing_type=sa.String(length=45),
        type_=sa.String(length=15),
        existing_nullable=True,
    )
