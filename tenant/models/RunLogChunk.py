"""Durable log chunks; live-window limits never delete these rows."""

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from tenant.models.base import Base


class RunLogChunk(Base):
    __tablename__ = "run_log_chunks"
    __table_args__ = (UniqueConstraint("run_id", "source", "generation", "position"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, init=False)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(192))
    generation: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
