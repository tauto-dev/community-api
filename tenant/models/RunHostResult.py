"""
RunHostResult Model

One host's PLAY RECAP counts for one run (ok, changed, failures...), parsed
from the runner's tauto_facts callback lines.
"""

from __future__ import annotations

from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tenant.models.base import Base


class RunHostResult(Base):
    __tablename__ = "run_host_results"
    __table_args__ = (UniqueConstraint("run_id", "host", name="uq_run_host_results_run_id_host"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    run_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Ansible's inventory_hostname (the host's address in Tauto inventories)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    ok: Mapped[int] = mapped_column(Integer, default=0)
    changed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    unreachable: Mapped[int] = mapped_column(Integer, default=0)
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    rescued: Mapped[int] = mapped_column(Integer, default=0)
    ignored: Mapped[int] = mapped_column(Integer, default=0)
    # Names of the tasks that changed the host (would change it, in check
    # mode). Empty for older runner images, which only send counts.
    changed_tasks: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        default_factory=list,
        server_default="[]",
    )
