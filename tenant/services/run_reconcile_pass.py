"""One reconciliation pass over a namespace: fail runs whose job is gone or past
its deadline, adopt runs no monitor is watching."""

from copy import copy
from datetime import datetime, timedelta

from shared.database import DatabaseManager
from shared.database.session import background_session_scope
from shared.observability.logging import get_logger
from tenant.models.KubernetesManager import KubernetesManager
from tenant.services import run_reconcile_failures
from tenant.services.playbook_runner import PlaybookRunner, start_run_monitor
from tenant.services.run_log_parsing import ensure_utc
from tenant.services.run_state import TERMINAL_STATUSES
from tenant.services.run_termination import (
    TerminationReason,
    build_termination_notice,
    build_timeout_notice,
)
from tenant.services.runner_types import RunTarget

logger = get_logger(__name__)


# The sweep spans every tenant database, so its locks live on the one database
# all tenant replicas share — the root DB.
def _namespace_lock_name(namespace: str) -> str:
    return f"tenant:run-reconciler:{namespace}"


def _get_non_terminal_runs(namespace: str):
    """Return every run that has not reached a terminal status.

    Selected by *exclusion*, matching the conditional UPDATE in
    ``_update_non_terminal_run``. An inclusion list ("running", "pending")
    silently loses any other non-terminal value the app can write — pod phase
    ``Unknown`` normalises to the literal "unknown", which is non-terminal, so
    it was persisted but invisible to every pass here and outlived
    JOB_MAX_EXECUTION_TIME forever.
    """
    from tenant.models.Run import Run

    try:
        if not DatabaseManager.database_exists(namespace):
            return []
        # Un-pooled: this scan visits every tenant each tick (see the scope).
        with background_session_scope(namespace) as session:
            runs = session.query(Run).filter(Run.status.notin_(TERMINAL_STATUSES)).all()
            # Detach and return as lightweight tuples to avoid session issues
            return [
                {
                    "id": r.id,
                    "name": r.name,
                    "status": r.status,
                    "runnedAt": r.runnedAt,
                    "target": RunTarget.of(r),
                }
                for r in runs
            ]
    except Exception as e:
        logger.warning("run_reconciler.query_failed", namespace=namespace, error=e)
        return []


def _adopt_if_unmonitored(namespace: str, run_name: str, kube: KubernetesManager) -> None:
    """Re-attach a monitor to a live Job whose monitoring replica disappeared.

    Only the replica that accepted the submission watches a run. When it dies
    the Kubernetes Job keeps going, but nothing records its outcome — the run
    would be force-failed at the timeout cap even though it succeeded, losing
    both its real status and its billed duration.

    Admission and the token-owned Redis claim belong to start_run_monitor, so
    a saturated replica does not claim work it cannot execute. Pending
    submission and running reservations are refreshed independently of polls.
    """
    runner = PlaybookRunner()
    # Share the resolved API transport, not each monitor's mutable event sink.
    runner._kube_manager = copy(kube)
    started = start_run_monitor(
        namespace,
        run_name,
        runner=runner,
        # The sidecar may not exist; fetching its logs then returns "" rather
        # than failing, so guessing the name costs nothing and keeps the VPN
        # section in the log of adopted runs that do have one.
        vpn_container_name=f"{run_name}-vpn",
    )
    if started:
        logger.info(
            "run.adopted",
            run_name=run_name,
            namespace=namespace,
        )


def _fail_orphaned_runs(namespace: str, runs: list[dict]) -> int:
    """Fail runs whose Kubernetes job no longer exists on their cluster.

    Runs whose Job *is* still live are instead checked for a monitoring
    replica and adopted when none is left (see ``_adopt_if_unmonitored``).

    Each run is checked against the cluster it actually executed on
    (run.execution_target / run.runner_id) — checking the wrong cluster would falsely fail
    a run that is still live on the other one.
    """
    fixed = 0
    managers: dict[RunTarget, KubernetesManager | None] = {}

    for run_info in runs:
        target = run_info.get("target") or RunTarget()

        if target not in managers:
            try:
                api_client = PlaybookRunner._resolve_kube_client(namespace, target)
                managers[target] = KubernetesManager(api_client=api_client) if api_client else None
            except Exception as e:
                logger.warning(
                    "run_reconciler.cluster_unreachable",
                    execution_target=target.execution_target,
                    runner=target.runner_name,
                    namespace=namespace,
                    error=e,
                )
                managers[target] = None

        kube = managers[target]
        if kube is None:
            continue

        try:
            exists, _, status_code = kube.does_job_exist(run_info["name"], namespace)
            if exists:
                _adopt_if_unmonitored(namespace, run_info["name"], kube)
            elif status_code != 404:
                # does_job_exist reports False for ANY ApiException, not only a
                # 404. A 403/500/timeout is an API problem, not proof the job is
                # gone: force-failing on it mass-fails live runs during a
                # cluster blip. Leave the run alone — the deadline pass above
                # still bounds it.
                logger.warning(
                    "run.job_check_failed",
                    name=run_info["name"],
                    namespace=namespace,
                    status_code=status_code,
                )
            else:
                run_reconcile_failures._mark_run_failed(
                    namespace,
                    run_info["name"],
                    build_termination_notice(
                        TerminationReason.JOB_VANISHED,
                        "The Kubernetes job no longer exists on the cluster.",
                    ),
                    reason_code=TerminationReason.JOB_VANISHED,
                )
                fixed += 1
        except Exception as e:
            logger.warning(
                "run.job_check_failed",
                name=run_info["name"],
                namespace=namespace,
                error=e,
            )

    return fixed


# ── 1. Startup sweep ────────────────────────────────────────────


def reconcile_namespace(
    namespace: str,
    *,
    now: datetime,
    max_exec: int,
    queue_max: int,
    check_cluster: bool,
) -> int:
    """Fix one namespace's stuck runs. Returns the number of runs fixed.

    Two passes, cheapest first. The time check is pure SQL so it runs every
    tick; the cluster check costs a Kubernetes API call, so the caller decides
    how often to pay for it via *check_cluster*.

    Ordering matters: a run already past its deadline is failed by the time
    check and never reaches the cluster pass, so the expensive call is only
    made for runs that still look alive.
    """
    fixed = 0
    remaining = []

    for run_info in _get_non_terminal_runs(namespace):
        runned_at = ensure_utc(run_info["runnedAt"])
        # A run still queued gets the much shorter deadline: it is holding a
        # slot while executing no playbook at all. "pending" is the live signal
        # for that — the monitor writes it from the pod phase within one poll.
        # ponytail: a run whose monitor never started stays at "running" and so
        # gets max_exec, not queue_max. The cluster pass and the max_exec pass
        # already cover that case.
        queued = run_info["status"] == "pending"
        deadline = queue_max if queued else max_exec
        if runned_at and (now - runned_at).total_seconds() > deadline:
            reason_code = (
                TerminationReason.QUEUE_TIMEOUT if queued else TerminationReason.EXECUTION_TIMEOUT
            )
            run_reconcile_failures._mark_run_failed(
                namespace,
                run_info["name"],
                build_timeout_notice(reason_code, deadline),
                # The moment the run actually hit its deadline, not now —
                # billing derives duration from this.
                finished_at=runned_at + timedelta(seconds=deadline),
                reason_code=reason_code,
            )
            fixed += 1
        else:
            remaining.append(run_info)

    if check_cluster and remaining:
        fixed += _fail_orphaned_runs(namespace, remaining)

    return fixed
