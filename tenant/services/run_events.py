"""Run lifecycle metrics shared by the play and run routes."""

from shared.observability.logging import get_logger

logger = get_logger(__name__)


def record_run_event(namespace: str, action: str) -> None:
    """Increment ``tauto_runs_total``. Metrics must never fail a request, so this never raises."""
    try:
        from shared.observability.metrics import counter

        counter("tauto_runs_total", "Total Ansible playbook runs by action and namespace").add(
            1, {"namespace": namespace, "action": action}
        )
    except Exception:
        logger.warning("run.metric_failed", namespace=namespace, action=action, exc_info=True)
