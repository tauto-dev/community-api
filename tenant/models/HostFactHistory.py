"""
HostFactHistory Model

What changed in a host's gathered facts, one row per run that changed them
(plus the first capture). ``host_facts`` keeps only the latest snapshot; this
keeps the trail. Written and pruned by ``tenant.services.host_facts``.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from tenant.models.base import Base

_JSON = JSON().with_variant(JSONB(), "postgresql")


class HostFactHistory(Base):
    __tablename__ = "host_fact_history"
    # One row per host and run: the monitor thread and the reconciler may both
    # persist the same run's facts, and the second insert must be a no-op.
    __table_args__ = (
        UniqueConstraint("host_name", "run_id", name="uq_host_fact_history_host_name_run_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    # Same key as HostFact.host_name
    host_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True, default="")
    host_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("hosts.id", ondelete="SET NULL"), default=None
    )
    # The snapshot as gathered (already whitelisted by the callback)
    facts: Mapped[dict] = mapped_column(_JSON, nullable=False, default_factory=dict)
    # [{"key", "before", "after"}] against the previous snapshot; [] = first capture
    changes: Mapped[list[dict]] = mapped_column(
        _JSON, nullable=False, default_factory=list, server_default="[]"
    )
    run_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("runs.id", ondelete="SET NULL"), default=None
    )
    run_name: Mapped[str] = mapped_column(String(64), default="")
    gathered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
