"""
Run Resource Snapshot Model

Stores an immutable record of every resource (and its revision) that was used
when a run was launched.  These rows survive resource deletion so run recaps
remain explainable.  They are cascade-deleted when the parent run is deleted.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from tenant.models import Base


class RunResourceSnapshot(Base):
    """Immutable snapshot of a resource used during a run."""

    __tablename__ = "run_resource_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    run_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("runs.id", ondelete="CASCADE"),
        nullable=False,
        default=0,
    )
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    resource_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    resource_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    revision: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
