"""
Project Model

Represents an Ansible project containing playbooks within a tenant.

Project source is never stored server-side: the job pod clones the repository
itself at run time (``tenant/services/playbook_runner.py``), so a project row is
pure metadata and has no filesystem footprint to create or reclaim.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from tenant.models.base import Base

if TYPE_CHECKING:
    from tenant.models.Credential import Credential


class Project(Base):
    """Ansible project containing playbooks."""

    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, default="")
    description: Mapped[str] = mapped_column(String(1024), default="")
    url: Mapped[str] = mapped_column(String(128), default="")
    branch: Mapped[str] = mapped_column(String(128), default="")
    path: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(64), default="")
    credential_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("credentials.id", ondelete="SET NULL"), default=None
    )
    credential: Mapped[Credential | None] = relationship(
        "Credential",
        backref="projects",
        lazy="selectin",
        foreign_keys=[credential_id],
        default=None,
    )
    # Galaxy / Automation Hub server the project's requirements.yml installs from
    galaxy_credential_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("credentials.id", ondelete="SET NULL"), default=None
    )
    galaxy_credential: Mapped[Credential | None] = relationship(
        "Credential", lazy="selectin", foreign_keys=[galaxy_credential_id], default=None
    )
    createdBy: Mapped[str] = mapped_column(String(64), default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), init=False
    )
