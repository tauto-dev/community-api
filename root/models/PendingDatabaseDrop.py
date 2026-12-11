"""
Tenant databases that still have to be dropped. Root database only.

A purge deletes the namespace row before it drops the tenant database (a row
with no database aborts startup on every replica; the reverse is harmless).
The row written here commits with that delete and is removed once the drop
succeeds, so the reaper can retry a drop that failed instead of leaving the
tenant's data behind with nothing pointing at it.

While a row exists its name cannot be used for a new namespace: the retry
would drop the new namespace's database.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from shared.models.bases import RootBase


class PendingDatabaseDrop(RootBase):
    __tablename__ = "pending_database_drops"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, init=False
    )
