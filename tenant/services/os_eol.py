"""
OS end-of-life lookup.

A bundled, hand-curated distro -> EOL-date table (``os_eol.json``, endoflife.date
values). Given the OS facts Ansible gathered for a host, decide whether that
release is still supported. No network, no target-side work.

Refresh ``os_eol.json`` by hand when releases age out; unknown releases fall
back to ``"unknown"`` and are never reported as a false "supported".
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Literal

_DATA_PATH = Path(__file__).with_name("os_eol.json")

# Days before the EOL date at which a release starts being flagged "approaching".
_APPROACHING_WINDOW_DAYS = 180

EolStatus = Literal["supported", "approaching", "eol", "unknown"]


def _load_table() -> dict[str, date]:
    raw: dict[str, str] = json.loads(_DATA_PATH.read_text())
    return {key: date.fromisoformat(value) for key, value in raw.items()}


_TABLE = _load_table()


def eol_for(
    distribution: str | None,
    version: str | None,
    major: str | None = None,
    *,
    today: date | None = None,
    window_days: int = _APPROACHING_WINDOW_DAYS,
) -> tuple[EolStatus, date | None]:
    """Return ``(status, eol_date)`` for a distribution/version.

    Matches ``"<distribution>|<version>"`` first, then ``"<distribution>|<major>"``.
    ``status`` is ``"eol"`` past the date, ``"approaching"`` within ``window_days``
    of it, ``"supported"`` otherwise, and ``"unknown"`` when the release is not in
    the bundled table.
    """
    if not distribution:
        return "unknown", None

    dist = distribution.strip()
    eol_date: date | None = None
    for candidate in (version, major):
        if candidate is None or candidate == "":
            continue
        eol_date = _TABLE.get(f"{dist}|{str(candidate).strip()}")
        if eol_date is not None:
            break

    if eol_date is None:
        return "unknown", None

    ref = today or date.today()
    if ref > eol_date:
        return "eol", eol_date
    if (eol_date - ref).days <= window_days:
        return "approaching", eol_date
    return "supported", eol_date


if __name__ == "__main__":
    assert eol_for("Debian", "10", "10", today=date(2026, 9, 3)) == (
        "eol",
        date(2024, 6, 30),
    )
    assert eol_for("Ubuntu", "22.04", "22", today=date(2026, 9, 3))[0] == "supported"
    assert eol_for("Ubuntu", "22.04", "22", today=date(2027, 3, 1))[0] == "approaching"
    assert eol_for("Debian", "99", "99", today=date(2026, 9, 3)) == ("unknown", None)
    assert eol_for("", None, None) == ("unknown", None)
    assert eol_for("RedHat", "8.9", "8", today=date(2026, 9, 3))[0] == "supported"
    print("os_eol self-check passed")
