"""Helpers shared by the statistics queries."""

from datetime import date, datetime


def parse_date(value: str | None) -> date | None:
    """Parse a YYYY-MM-DD string into a date, or None."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def classify_status(raw: str) -> str | None:
    """Map a raw run status string to 'failed' or 'succeed', or None."""
    val = (raw or "").lower()
    if val.startswith("fail"):
        return "failed"
    if val.startswith("succ") or val == "ok":
        return "succeed"
    return None
