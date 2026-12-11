"""
Schedule Model

Runs a play (optionally with launch-time overrides) or a workflow on a cron
schedule: exactly one of ``play_id`` and ``workflow_id`` is set.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from tenant.models.base import Base

if TYPE_CHECKING:
    from tenant.models.Play import Play
    from tenant.models.Workflow import Workflow


class Schedule(Base):
    __tablename__ = "schedules"
    __table_args__ = (
        UniqueConstraint("play_id", "name", name="uq_schedules_play_id_name"),
        UniqueConstraint("workflow_id", "name", name="uq_schedules_workflow_id_name"),
        CheckConstraint(
            "(play_id IS NULL) <> (workflow_id IS NULL)", name="ck_schedules_one_target"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    play_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("plays.id", ondelete="CASCADE"), nullable=True, init=False
    )
    workflow_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workflows.id", ondelete="CASCADE"), nullable=True, init=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # Five-field cron expression, read in `timezone` (IANA name)
    cron: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # RunOverrides JSON ("" = run the play as saved)
    overrides: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Next fire time (UTC); None while disabled. The sweep fires a schedule by
    # moving this forward with a conditional UPDATE, so one replica wins.
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None, index=True
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_run_name: Mapped[str] = mapped_column(String(128), default="", server_default="")
    # Why the last tick did not start a run ("" = it did)
    last_error: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )
    # One-way on purpose: deleting a play leaves its schedules to the FK's
    # ON DELETE CASCADE instead of the ORM trying to null play_id.
    play: Mapped[Play | None] = relationship("Play", lazy="selectin", default=None)
    workflow: Mapped[Workflow | None] = relationship("Workflow", lazy="selectin", default=None)
