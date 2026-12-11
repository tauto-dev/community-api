"""Choosing an external runner for a new run, within per-runner caps.

A runner's load is its non-terminal Run rows plus *claims*: submissions that
picked it but have not persisted their Run row yet (see ``run_claims``).

Choosing and claiming happen under a per-namespace advisory lock, so two
replicas cannot both see the last free slot. The lock covers only the pick,
not the whole submission.
"""

from fastapi import HTTPException, status
from sqlalchemy.exc import SQLAlchemyError

from shared.database.locks import advisory_lock, lock_key
from shared.env import is_community
from shared.models.KubernetesCluster import TenantKubernetesCluster
from shared.observability.logging import get_logger
from tenant.services.monitor_admission import capacity_error
from tenant.services.run_claims import RUNNER_CLAIMS
from tenant.services.runner_lookup import active_runs_by_runner, enabled_runners, get_runner
from tenant.services.runner_types import RunTarget

logger = get_logger(__name__)

_LOCK_TIMEOUT_SECONDS = 5.0


def external_runners_unavailable() -> HTTPException:
    """422 for a customer-runner play in community, where no runner can exist."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="external_runners_unavailable"
    )


def reserve_runner(
    namespace: str, job_name: str, candidates: list[TenantKubernetesCluster]
) -> TenantKubernetesCluster:
    """Claim the least-loaded candidate that has room; ties go to the oldest.

    Raises the retryable 503 ``capacity_error`` when every candidate is at its
    ``max_concurrent_runs``, the scheduling lock is contended, or the load
    cannot be read — no Run row is created, the client retries.
    """
    with advisory_lock(
        namespace, lock_key(f"tenant:runner-schedule:{namespace}"), _LOCK_TIMEOUT_SECONDS
    ) as held:
        if not held:
            raise capacity_error("runner scheduling")
        try:
            runs = active_runs_by_runner(namespace)
        except SQLAlchemyError as e:
            # Unknown load must not read as idle, nor surface as a blind 500.
            logger.warning("runner.load_unavailable", namespace=namespace, error=str(e))
            raise capacity_error("runner scheduling") from e
        claims = RUNNER_CLAIMS.counts(namespace, [r.id for r in candidates])
        load = {r.id: runs.get(r.id, 0) + claims.get(r.id, 0) for r in candidates}
        free = [
            r
            for r in candidates
            if r.max_concurrent_runs is None or load[r.id] < r.max_concurrent_runs
        ]
        if not free:
            logger.info(
                "runner.capacity_exhausted",
                namespace=namespace,
                runners=[r.name for r in candidates],
            )
            raise capacity_error(
                message="Every eligible runner is at its concurrent-run limit; retry once a run finishes."
            )
        chosen = min(free, key=lambda r: (load[r.id], r.id))
        RUNNER_CLAIMS.add(namespace, chosen.id, job_name)
        return chosen


def schedule_target(
    namespace: str, run_on: str, runner_id: int | None = None, job_name: str = ""
) -> RunTarget:
    """Choose where a new run executes, from the play's run_on and runner.

    - "tauto": the app cluster.
    - "customer": the pinned runner, else the least-busy enabled one;
      raises ValueError when there is none (never falls back to the managed cluster).
    - "auto": the least-busy enabled runner, else the app cluster.

    Choosing a runner claims a slot on it for ``job_name`` (released by
    ``releases_run_claims``); every eligible runner being at its
    max_concurrent_runs raises the retryable 503 instead — a full runner
    never overflows onto the per-second-billed managed cluster.
    """
    run_on = (run_on or "auto").lower()
    if is_community():
        # Never touches TenantKubernetesCluster; a stale "customer" play is refused, not moved.
        if run_on == "customer":
            raise external_runners_unavailable()
        return RunTarget("tauto")
    if run_on == "tauto":
        return RunTarget("tauto")
    if run_on == "customer" and runner_id is not None:
        runner = get_runner(namespace, runner_id)
        if runner is None:
            raise ValueError(
                "The runner this play is pinned to no longer exists. "
                "Pick another runner in the play's settings."
            )
        if not runner.enabled:
            raise ValueError(
                f"Runner '{runner.name}' is disabled. Enable it in Workspace → "
                "Infrastructure or pick another runner in the play's settings."
            )
        candidates = [runner]
    else:
        candidates = enabled_runners(namespace)
    if not candidates:
        if run_on == "customer":
            raise ValueError(
                "No enabled external runner in this workspace. Add or enable one in "
                'Workspace → Infrastructure, or set the play to run on "Auto" or "Managed cluster".'
            )
        return RunTarget("tauto")
    runner = reserve_runner(namespace, job_name, candidates)
    return RunTarget("customer", runner.id, runner.name)
