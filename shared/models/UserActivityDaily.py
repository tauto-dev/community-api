"""
One row per user per UTC day on which they obtained a session token.

Feeds DAU/WAU/MAU and retention KPIs. Cannot be backfilled: days before this
table existed are simply absent.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import Date, ForeignKey, Index, Integer
from sqlalchemy.orm import Mapped, mapped_column

from shared.models.bases import RootBase


class UserActivityDaily(RootBase):
    __tablename__ = "user_activity_daily"
    # The PK leads with user_id; KPI scans filter on day.
    __table_args__ = (Index("ix_user_activity_daily_day", "day"),)

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
