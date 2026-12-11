"""
Daily KPI rollups for the admin console. Root database only.

Run data lives in one database per tenant, so the admin console cannot query
it live: ``admin.services.kpi_rollup`` folds each tenant's recent runs
into ``kpi_namespace_daily``, and snapshots platform-wide totals that have no
history of their own (namespace states) into ``kpi_platform_daily``.

Both are derived and safe to rebuild: every write is an upsert of a whole
row, so ``admin.cli kpi-backfill`` can recompute any range.

``kpi_rollup_schedule`` is the rollup's work queue: one row per namespace with
the time it is next due, claimed with ``FOR UPDATE SKIP LOCKED`` so admin
replicas share the fleet (see ``admin.services.kpi_schedule``).
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, Float, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from shared.models.bases import RootBase

_JSON = JSON().with_variant(JSONB(), "postgresql")


class KpiNamespaceDaily(RootBase):
    __tablename__ = "kpi_namespace_daily"
    __table_args__ = (Index("ix_kpi_namespace_daily_day", "day"),)

    # No FK: rows outlive the namespace, so history survives a purge.
    namespace_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    runs_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    runs_succeeded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    runs_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    runs_other: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    seconds_tauto: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    seconds_customer: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    queue_p50: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    queue_p95: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    duration_p95: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    # {termination_reason: count} for runs that ended abnormally.
    termination_reasons: Mapped[dict] = mapped_column(_JSON, nullable=False, default_factory=dict)
    # Current host count; only meaningful on the day it was computed.
    hosts_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )


class KpiPlatformDaily(RootBase):
    __tablename__ = "kpi_platform_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    users_total: Mapped[int] = mapped_column(Integer, nullable=False)
    users_verified: Mapped[int] = mapped_column(Integer, nullable=False)
    # {"active": n, "orphaned": n, "closed": n}
    namespaces_by_state: Mapped[dict] = mapped_column(_JSON, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )


class KpiRollupSchedule(RootBase):
    __tablename__ = "kpi_rollup_schedule"
    __table_args__ = (Index("ix_kpi_rollup_schedule_next_run_at", "next_run_at"),)

    namespace_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Due when in the past; pushed forward by a claim (the lease), a success
    # (the interval) or a failure (the backoff).
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
