"""SQL helpers for reporting queries, portable across PostgreSQL and SQLite."""

from __future__ import annotations

from sqlalchemy import func, literal_column, text
from sqlalchemy.orm import Session


def utc_day(db: Session, column):
    """``date(column)`` in UTC whatever the session time zone. The zone is a
    literal, not a bind parameter, so the expression can be grouped by."""
    if db.get_bind().dialect.name == "postgresql":
        return func.date(func.timezone(literal_column("'UTC'"), column))
    return func.date(column)


def statement_timeout(db: Session, ms: int) -> None:
    """Bound every query of the current transaction (PostgreSQL only)."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT set_config('statement_timeout', :ms, true)"), {"ms": str(ms)})
