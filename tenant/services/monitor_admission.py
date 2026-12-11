"""Request admission precedes side effects; overload is retryable, never queued."""

import os
from functools import wraps

from fastapi import HTTPException

from tenant.services.monitor_capacity import BoundedWorkPool

RUN_MONITOR_MAX_WORKERS = int(os.getenv("RUN_MONITOR_MAX_WORKERS", "16"))
MONITORS = BoundedWorkPool(RUN_MONITOR_MAX_WORKERS, "tauto-run-monitor", leases=True)
CLEANUPS = BoundedWorkPool(int(os.getenv("RUN_CLEANUP_MAX_WORKERS", "2")), "tauto-run-cleanup")


def capacity_error(kind: str = "monitor", message: str | None = None) -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={
            "code": "run_capacity_exhausted",
            "message": message or f"Run {kind} capacity is unavailable; retry later.",
            "retryable": True,
        },
        headers={"Retry-After": "5"},
    )


def admitted_run(method):
    @wraps(method)
    def run(self, play, fernet_key, job_name, namespace, user_id, **kwargs):
        reservation = MONITORS.reserve(namespace, job_name)
        if reservation is None:
            raise capacity_error()
        self._monitor_reservation = reservation
        try:
            return method(self, play, fernet_key, job_name, namespace, user_id, **kwargs)
        finally:
            if not reservation.submitted:
                reservation.release()

    return run


def admitted_cleanup(method):
    @wraps(method)
    def cancel(self, job_name, namespace):
        reservation = CLEANUPS.reserve(namespace, job_name)
        if reservation is None:
            raise capacity_error("cleanup")
        self._cleanup_reservation = reservation
        try:
            return method(self, job_name, namespace)
        finally:
            if not reservation.submitted:
                reservation.release()

    return cancel


def shutdown(*, wait: bool = True):
    MONITORS.shutdown(wait=wait)
    CLEANUPS.shutdown(wait=wait)
