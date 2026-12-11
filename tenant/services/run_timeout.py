"""
Helpers for consistent run timeout messaging.
"""

from __future__ import annotations

import os

JOB_TIMEOUT_ENV_VAR = "JOB_MAX_EXECUTION_TIME"
_DEFAULT_JOB_TIMEOUT_SECONDS = 3600
RUN_QUEUE_TIMEOUT_ENV_VAR = "RUN_MAX_QUEUE_TIME"
_DEFAULT_RUN_QUEUE_TIMEOUT_SECONDS = 600
_TIMEOUT_REASONS = {"deadlineexceeded", "timeout"}


def get_job_timeout_seconds() -> int:
    """Return the configured run timeout in seconds."""
    return int(os.getenv(JOB_TIMEOUT_ENV_VAR, str(_DEFAULT_JOB_TIMEOUT_SECONDS)))


def get_run_queue_timeout_seconds() -> int:
    """Return how long a run may sit queued before it is failed.

    A pod that never schedules — no capacity, an unsatisfiable nodeSelector, an
    image that will not pull — otherwise holds "pending" for the whole
    JOB_MAX_EXECUTION_TIME while executing nothing at all. This is the much
    shorter bound for that case.

    Clamped to the execution timeout: a misconfigured queue cap must never
    extend a run past JOB_MAX_EXECUTION_TIME.
    """
    configured = int(os.getenv(RUN_QUEUE_TIMEOUT_ENV_VAR, str(_DEFAULT_RUN_QUEUE_TIMEOUT_SECONDS)))
    return min(configured, get_job_timeout_seconds())


def build_run_timeout_notice(timeout_seconds: int | None = None) -> str:
    """Return the canonical user-facing timeout reason."""
    seconds = timeout_seconds if timeout_seconds is not None else get_job_timeout_seconds()
    return f"Run terminated after reaching {JOB_TIMEOUT_ENV_VAR} ({seconds}s)."


def is_timeout_reason(reason: str | None) -> bool:
    """Detect timeout-related failure reasons reported by Kubernetes or the app."""
    normalized = (reason or "").strip().lower()
    return (
        normalized in _TIMEOUT_REASONS
        or "exceeded max execution time" in normalized
        or JOB_TIMEOUT_ENV_VAR.lower() in normalized
    )


def append_log_notice(logs: str | None, notice: str) -> str:
    """Append a single notice to a log block without duplicating it."""
    clean_notice = (notice or "").strip()
    existing = (logs or "").rstrip()

    if not clean_notice:
        return existing
    if not existing:
        return clean_notice
    if existing.endswith(clean_notice):
        return existing
    return f"{existing}\n{clean_notice}"
