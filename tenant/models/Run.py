"""
Run Model

Represents a playbook execution record within a tenant.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    DDL,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from tenant.models.base import Base

if TYPE_CHECKING:
    from tenant.models.Play import Play


class Run(Base):
    """Ansible playbook execution record."""

    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    # Named to match the chain (uq_runs_name), not the naming convention.
    __table_args__ = (
        UniqueConstraint("name", name="uq_runs_name"),
        # The reconciler asks every tenant for its non-terminal runs every
        # minute; almost every row is terminal, so a partial index keeps that a
        # lookup instead of a table scan. The predicate must stay the exact
        # complement of run_state.TERMINAL_STATUSES (tests/unit/tenant/test_run_indexes.py).
        Index(
            "ix_runs_active",
            "id",
            postgresql_where=text("status NOT IN ('succeeded', 'failed', 'cancelled')"),
            sqlite_where=text("status NOT IN ('succeeded', 'failed', 'cancelled')"),
        ),
        # The runs list searches name ILIKE '%term%', which a btree cannot serve.
        # Needs pg_trgm (created by the migration); Postgres only.
        Index(
            "ix_runs_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    play_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("plays.id", ondelete="SET NULL"), index=True, default=None
    )
    play: Mapped[Play | None] = relationship("Play", backref="runs", default=None)
    # "play", or "inventory_sync" for an inventory source's sync job (never billed).
    kind: Mapped[str] = mapped_column(String(16), default="play", server_default="play")
    inventory_source_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("inventory_sources.id", ondelete="SET NULL"), index=True, default=None
    )
    status: Mapped[str] = mapped_column(String(16), default="")
    stackTrace: Mapped[str] = mapped_column(Text, default="", deferred=True)
    # JSON of the RunOverrides the run was launched with ("" = the play as saved);
    # a rerun replays them.
    launch_overrides: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Launched with --check (the play's setting or a launch override). Drift
    # reports compare a check run with the previous check run of its play.
    check_mode: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Commit the runner cloned (from the tauto_facts callback); "" until known
    scm_revision: Mapped[str] = mapped_column(String(64), default="", server_default="")
    runnedAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    runnedBy: Mapped[str] = mapped_column(String(64), default="")

    # ── Execution timing ─────────────────────────────────────────
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    # Indexed: the billing usage sweep and the admin KPI rollup both scan by it.
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None, index=True
    )
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    queue_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    # Pure ansible-playbook wall-time (excludes VPN sidecar wait, git clone,
    # pod scheduling) — parsed from the ansible `timer` callback. This, not
    # duration_seconds, is what billing meters.
    playbook_duration_seconds: Mapped[float | None] = mapped_column(
        Float, nullable=True, default=None
    )
    # Did ansible-playbook actually start? Billing gates on this: a run that died
    # in setup (VPN sidecar, git clone, image pull) consumed no execution time and
    # must not be charged, however long its pod lived. NULL means "unknown" — rows
    # predating this column, or runs whose logs were lost — and stays billable, so
    # a log-capture failure can never silently zero an invoice.
    playbook_started: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    playbook_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # "tauto" = default infra, "customer" = tenant-provided cluster
    execution_target: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)
    # The external runner a "customer" run executed on. runner_name is a
    # snapshot, so history keeps the name after the runner is renamed or deleted.
    # Indexed: every submission counts a runner's unfinished runs by it.
    runner_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("kubernetes_clusters.id", ondelete="SET NULL"), index=True, default=None
    )
    runner_name: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)

    # Ephemeral VPN credential (e.g. Tailscale key id) minted for this run,
    # revoked once the run reaches a terminal state. NULL when the run had no
    # connected network or used a static (non-ephemeral) credential.
    vpn_cleanup_token: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)

    # Why the run ended, when it ended abnormally — see
    # tenant/services/run_termination.TerminationReason for the vocabulary.
    # NULL means it ended normally, or predates this column.
    termination_reason: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)


# The name trigram index needs pg_trgm. Migrations create it (f264ddc6e193);
# this covers schemas built straight from the models (tests, create_all).
event.listen(
    Run.__table__,
    "before_create",
    DDL("CREATE EXTENSION IF NOT EXISTS pg_trgm").execute_if(dialect="postgresql"),
)
