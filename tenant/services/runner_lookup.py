"""Read access to the tenant's external runners (TenantKubernetesCluster rows).

Uses **standalone** sessions (not the thread-local scoped session) so a lookup
never calls ``remove()`` on the session its caller (a route handler or
``PlaybookRunner``) is still using. Rows are ``expunge``d before the session
closes so their scalar attributes stay readable.
"""

from collections.abc import Callable

from sqlalchemy import func
from sqlalchemy.orm import Session, sessionmaker

from shared.database import DatabaseManager
from shared.models.KubernetesCluster import TenantKubernetesCluster
from shared.observability.logging import get_logger
from tenant.models.Run import Run
from tenant.services.run_state import TERMINAL_STATUSES

logger = get_logger(__name__)


def _detached[T](namespace: str, query: Callable[[Session], T], default: T) -> T:
    try:
        session = sessionmaker(bind=DatabaseManager.get_engine(namespace))()
        try:
            result = query(session)
            session.expunge_all()
            return result
        finally:
            session.close()
    except Exception:
        logger.debug("runner_lookup.query_failed", namespace=namespace, exc_info=True)
        return default


def active_run_counts(session: Session) -> dict[int, int]:
    """Non-terminal runs per runner id — the load the picker balances."""
    rows = (
        session.query(Run.runner_id, func.count(Run.id))
        .filter(Run.runner_id.isnot(None), Run.status.notin_(TERMINAL_STATUSES))
        .group_by(Run.runner_id)
        .all()
    )
    return {runner_id: count for runner_id, count in rows}


def get_runner(namespace: str, runner_id: int) -> TenantKubernetesCluster | None:
    return _detached(namespace, lambda s: s.get(TenantKubernetesCluster, runner_id), None)


def list_runners(namespace: str) -> list[TenantKubernetesCluster]:
    return _detached(
        namespace,
        lambda s: s.query(TenantKubernetesCluster).order_by(TenantKubernetesCluster.id).all(),
        [],
    )


def enabled_runners(namespace: str) -> list[TenantKubernetesCluster]:
    """Runners new runs may be scheduled on, oldest first."""
    return _detached(
        namespace,
        lambda s: (
            s.query(TenantKubernetesCluster)
            .filter(TenantKubernetesCluster.enabled.is_(True))
            .order_by(TenantKubernetesCluster.id)
            .all()
        ),
        [],
    )


def active_runs_by_runner(namespace: str) -> dict[int, int]:
    """``active_run_counts`` on a standalone session. Raises when the DB is
    unreachable: an unknown load must not read as "every runner is idle"."""
    session = sessionmaker(bind=DatabaseManager.get_engine(namespace))()
    try:
        return active_run_counts(session)
    finally:
        session.close()
