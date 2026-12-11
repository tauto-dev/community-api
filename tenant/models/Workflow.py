"""
Workflow models: a graph of plays and approval steps, and its runs.

A workflow's graph is one JSON document (``Workflow.graph``): nodes keyed by a
short ``key`` (``kind`` "play" with a ``play_id`` and launch ``overrides``, or
"approval"), and edges with a ``condition`` (success, failure, always). Saving
checks it (tenant/services/workflow_graph.py). A launch copies the graph into
its ``WorkflowRun`` and creates one ``WorkflowNodeRun`` per node; the engine
(tenant/services/workflow_engine.py) moves those along.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tenant.models.base import Base

_JSON = JSON().with_variant(JSONB(), "postgresql")


class Workflow(Base):
    __tablename__ = "workflows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    graph: Mapped[dict] = mapped_column(
        _JSON, default_factory=lambda: {"nodes": [], "edges": []}, server_default="{}"
    )
    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )


# Workflow run: running <-> awaiting_approval -> succeeded | failed | denied | cancelled
# ("denied": failed only because an approval was denied, with nothing to handle it)
WORKFLOW_ACTIVE = ("running", "awaiting_approval")
# Node run: pending -> launching -> running -> succeeded | failed (play; launching
# -> deferred -> launching again while its VPN network or the cluster is busy),
# pending -> awaiting_approval -> approved | denied | timed_out (approval),
# or skipped (no matching parent edge) / cancelled (workflow cancelled).
NODE_DONE = ("succeeded", "failed", "approved", "denied", "timed_out", "skipped", "cancelled")


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    workflow_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workflows.id", ondelete="SET NULL"), index=True, default=None
    )
    # The workflow's name at launch: the run outlives a rename or a delete.
    workflow_name: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(24), default="running", index=True)
    # The graph as launched (node overrides keep their secrets sealed).
    graph: Mapped[dict] = mapped_column(_JSON, default_factory=dict)
    launchedBy: Mapped[str] = mapped_column(String(64), default="")
    # The push that started it (inbound_webhooks.Push), handed to each play step.
    trigger: Mapped[dict | None] = mapped_column(_JSON, default=None)
    message: Mapped[str] = mapped_column(Text, default="", server_default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    nodes: Mapped[list[WorkflowNodeRun]] = relationship(
        "WorkflowNodeRun",
        back_populates="workflow_run",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="WorkflowNodeRun.id",
        default_factory=list,
    )


class WorkflowNodeRun(Base):
    __tablename__ = "workflow_node_runs"
    __table_args__ = (UniqueConstraint("workflow_run_id", "node_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    workflow_run_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("workflow_runs.id", ondelete="CASCADE"), index=True, init=False
    )
    node_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="pending")
    # The play run this node started (Run.name), if any.
    run_name: Mapped[str] = mapped_column(String(128), default="", server_default="", index=True)
    message: Mapped[str] = mapped_column(Text, default="", server_default="")
    decided_by: Mapped[str] = mapped_column(String(64), default="", server_default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    workflow_run: Mapped[WorkflowRun] = relationship(
        "WorkflowRun", back_populates="nodes", init=False
    )
