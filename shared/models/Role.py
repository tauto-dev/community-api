"""
Role Model

Defines roles and permissions within a tenant namespace.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from shared.models.bases import TenantBase


class Role(TenantBase):
    """Role definition with permissions for a tenant namespace."""

    __tablename__ = "roles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    name: Mapped[str] = mapped_column(String(64), unique=True, default="")
    description: Mapped[str] = mapped_column(String(1024), unique=False, default="")
    # {resource: "rwd"}. JSONB, not the pickle it used to be: readable in SQL
    # and never unpickled. Reassign the dict to change it (no in-place tracking).
    endpoints: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), unique=False, default_factory=dict
    )
    createdBy: Mapped[str] = mapped_column(String(64), unique=False, default="")
    createdAt: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), unique=False, init=False
    )
    updatedBy: Mapped[str] = mapped_column(String(64), unique=False, default="")
    updatedAt: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), unique=False, init=False
    )
