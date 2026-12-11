"""Pure parsing of run logs into billing/timing metadata.

Billing reads these: only ansible-playbook execution time is charged, never pod
setup (VPN wait, git clone, image pull).
"""

import re
from datetime import UTC, datetime

from shared.observability.logging import get_logger

logger = get_logger(__name__)


def ensure_utc(dt: datetime | None) -> datetime | None:
    """Coerce a possibly naive datetime to timezone-aware UTC.

    Postgres/psycopg can return ``DateTime(timezone=True)`` columns as naive
    datetimes; normalizing before arithmetic avoids ``can't subtract
    offset-naive and offset-aware datetimes`` errors.
    """
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


# Kubernetes hands us logs with `timestamps=True` (see KubernetesManager), so
# every stored line begins with an RFC3339 stamp before any ansible output:
#   2026-08-01T17:51:29.305142389Z PLAY [test] ****
# Anything anchoring at line start has to skip it or it silently matches nothing.
_LOG_TIMESTAMP_PREFIX = r"(?:\d{4}-\d{2}-\d{2}T[0-9:.]+Z\s+)?"

# Ansible's per-play banner — the first thing printed once execution actually
# begins. Same marker the log viewer classifies on (front log-parser.ts), with a
# tolerance for the ANSI colour prefix the runner may emit ahead of it.
_PLAY_HEADER_RE = re.compile(rf"^{_LOG_TIMESTAMP_PREFIX}(?:\x1b\[[0-9;]*m)*PLAY \[", re.MULTILINE)

# Same banner, but capturing the RFC3339 stamp — used to bill a run whose ansible
# process was killed (user stop, timeout) before the `timer` callback could print
# its wall-time. `finished_at - <first PLAY stamp>` is the playbook execution time,
# free setup (VPN wait, git clone, pod start) excluded.
_FIRST_PLAY_TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T[\d:.]+Z)\s+(?:\x1b\[[0-9;]*m)*PLAY \[", re.MULTILINE
)

# The `timer` callback's closing line, at line start (a playbook's own debug or
# stdout output is indented and quoted, never at column 0). A task can still
# write raw lines to the container's stdout, so callers take the last match and
# floor it with the Kubernetes stamps (see _parse_playbook_duration).
_TIMER_CALLBACK_RE = re.compile(
    r"^(?:(\d{4}-\d{2}-\d{2}T[\d:.]+Z)\s+)?(?:\x1b\[[0-9;]*m)*"
    r"Playbook run took (\d+) days?, (\d+) hours?, (\d+) minutes?, (\d+) seconds",
    re.MULTILINE,
)


def _playbook_started(logs: str) -> bool | None:
    """Did ansible-playbook get as far as running a play?

    Billing gates on this: setup (VPN sidecar readiness, git clone, image pull)
    is free, so a run that never reached a play must not be charged for the
    pod time it burned failing. A play that started and then failed, or was
    killed, *is* billable — execution happened.

    Returns ``None`` when there are no logs to judge by. That is deliberately
    not ``False``: unknown stays billable, so losing the log blob can never
    silently zero an invoice.
    """
    if not logs:
        return None
    return bool(_PLAY_HEADER_RE.search(logs))


def _parse_playbook_duration(logs: str, started_at: datetime | None = None) -> float | None:
    """Extract pure ansible-playbook wall-time from the ``timer`` callback line.

    Only this — not pod lifetime — should ever be billed: VPN sidecar
    readiness waits and git clone happen before ansible-playbook starts.
    Returns None if the line is missing (e.g. the process was killed before
    the callback could print, such as a timeout).

    The printed value is playbook output, so a playbook can forge it. The last
    line wins (the real one prints after every task), and the result never goes
    below the Kubernetes-stamped span from ``started_at`` (first PLAY banner) to
    that line: the timer starts before the first banner, so a genuine run is
    unaffected, while a forged "0 seconds" still bills the observed time.
    """
    matches = list(_TIMER_CALLBACK_RE.finditer(logs or ""))
    if not matches:
        return None
    match = matches[-1]
    days, hours, minutes, seconds = (int(g) for g in match.groups()[1:])
    duration = float(((days * 24 + hours) * 60 + minutes) * 60 + seconds)
    stamp = _parse_log_stamp(match.group(1)) if match.group(1) else None
    started_at = ensure_utc(started_at)
    if stamp is not None and started_at is not None:
        # int(): the timer truncates to whole seconds, so must the floor.
        duration = max(duration, float(int((stamp - started_at).total_seconds())))
    return duration


def _parse_log_stamp(raw: str) -> datetime | None:
    """Parse a Kubernetes RFC3339 log stamp (nanosecond precision, ``Z``)."""
    date, _, frac = raw[:-1].partition(".")  # drop trailing 'Z'
    # datetime.fromisoformat rejects >6 fractional digits (k8s prints 9).
    iso = f"{date}.{frac[:6]}+00:00" if frac else f"{date}+00:00"
    try:
        return datetime.fromisoformat(iso)
    except ValueError:
        return None


def _parse_first_play_timestamp(logs: str) -> datetime | None:
    """Log stamp of the first ``PLAY [`` banner, or None if it can't be read.

    Fallback billing anchor for runs killed before the ``timer`` callback: the
    Kubernetes per-line stamp (``timestamps=True``) on the first play banner
    marks when ansible-playbook execution actually began. Returns None when the
    banner is missing or the log source carried no stamp — the caller then
    leaves the run unbilled rather than guess pod lifetime.
    """
    match = _FIRST_PLAY_TS_RE.search(logs or "")
    return _parse_log_stamp(match.group(1)) if match else None


def _completion_metadata(run, finished_at: datetime, logs: str = "", log_metadata=None) -> dict:
    """Terminal timing metadata for a Run, as column values (best-effort)."""
    finished_at_utc = ensure_utc(finished_at)
    assert finished_at_utc is not None
    values: dict = {"finished_at": finished_at_utc}
    started_at = ensure_utc(run.started_at)
    runned_at: datetime | None = ensure_utc(run.runnedAt)
    try:
        if started_at:
            values["duration_seconds"] = (finished_at_utc - started_at).total_seconds()
        if runned_at and started_at:
            values["queue_duration_seconds"] = (started_at - runned_at).total_seconds()
        log_metadata = log_metadata or {}
        first_play = log_metadata.get(
            "playbook_started_at", getattr(run, "playbook_started_at", None)
        )
        if not isinstance(first_play, datetime):
            first_play = _parse_first_play_timestamp(logs)
        playbook_duration = _parse_playbook_duration(logs, first_play)
        stored_duration = log_metadata.get(
            "playbook_duration_seconds", getattr(run, "playbook_duration_seconds", None)
        )
        if isinstance(stored_duration, (int, float)) and playbook_duration is None:
            playbook_duration = stored_duration
        stored_started = log_metadata.get(
            "playbook_started", getattr(run, "playbook_started", None)
        )
        started = True if stored_started is True else _playbook_started(logs)
        if getattr(run, "kind", "play") == "inventory_sync":
            # Inventory syncs are free, also when their logs were lost (None
            # would otherwise stay billable).
            started = False
        if playbook_duration is None and started:
            # Killed before the `timer` line printed (user stop, timeout) but a
            # play did run: bill first-PLAY-stamp → finish, not pod lifetime.
            first_play = ensure_utc(first_play)
            if first_play is not None:
                derived = (finished_at_utc - first_play).total_seconds()
                if derived > 0:  # guard the reconciler's backdated finished_at
                    playbook_duration = derived
        values["playbook_duration_seconds"] = playbook_duration
        values["playbook_started"] = started
    except Exception:  # never block the status write on timing metadata
        # Not harmless, though: a run with no playbook duration is not billed.
        # So log the traceback, count it, and keep a duration that was already
        # measured while the run was live.
        logger.exception("run.timing_metadata_failed", name=run.name)
        _count_timing_failure()
        stored = (log_metadata or {}).get(
            "playbook_duration_seconds", getattr(run, "playbook_duration_seconds", None)
        )
        if isinstance(stored, (int, float)):
            values.setdefault("playbook_duration_seconds", stored)
    return values


def _count_timing_failure() -> None:
    try:
        from shared.observability.metrics import counter

        counter(
            "tauto_run_timing_metadata_failures_total",
            "Runs whose timing metadata could not be computed at completion",
        ).add(1)
    except Exception:
        pass
