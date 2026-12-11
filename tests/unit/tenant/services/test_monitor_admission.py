from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from tenant.services import monitor_admission as admission
from tenant.services import playbook_runner as pr
from tenant.services import run_monitor_heartbeat as heartbeat
from tenant.services import runner_cancel
from tenant.services.monitor_capacity import BoundedWorkPool

pytestmark = pytest.mark.unit


def test_monitor_admission_bounds_blocked_and_queued_work(monkeypatch):
    """A worker limit alone accepts every runner and retains an unbounded queue."""
    gate = Event()
    redis = MagicMock()
    redis.set.return_value = True
    redis.eval.return_value = 1
    monkeypatch.setattr(heartbeat, "get_redis", lambda: redis)
    pool = BoundedWorkPool(admission.RUN_MONITOR_MAX_WORKERS, "test-monitor", leases=True)
    monkeypatch.setattr(pr, "MONITORS", pool)
    runners = [
        SimpleNamespace(_kube_manager=object(), _stream_logs=lambda *args: gate.wait(10))
        for _ in range(admission.RUN_MONITOR_MAX_WORKERS + 20)
    ]
    try:
        accepted = sum(
            pr.start_run_monitor("admission-test", f"job-{i}", runner=runner)
            for i, runner in enumerate(runners)
        )
        assert accepted == admission.RUN_MONITOR_MAX_WORKERS
    finally:
        gate.set()
        pool.shutdown()


@pytest.fixture
def lease_store(monkeypatch):
    """Model Redis atomic NX and compare-token scripts, including forced expiry."""
    store = {}
    redis = MagicMock()

    def claim(key, owner, **kwargs):
        if key in store:
            return False
        store[key] = owner
        return True

    def evaluate(script, count, key, owner, *args):
        if store.get(key) != owner:
            return 0
        if '"DEL"' in script:
            del store[key]
        return 1

    redis.set.side_effect = claim
    redis.eval.side_effect = evaluate
    monkeypatch.setattr(heartbeat, "get_redis", lambda: redis)
    return store


@pytest.fixture
def pools(monkeypatch, lease_store):
    monitor = BoundedWorkPool(1, "test-monitor", leases=True)
    cleanup = BoundedWorkPool(1, "test-cleanup")
    monkeypatch.setattr(admission, "MONITORS", monitor)
    monkeypatch.setattr(pr, "MONITORS", monitor)
    monkeypatch.setattr(admission, "CLEANUPS", cleanup)
    yield monitor, cleanup
    monitor.shutdown()
    cleanup.shutdown()


def test_overload_rejects_before_kubernetes_or_database_creation(pools):
    monitor, _ = pools
    monitor.reserve("tenant-a", "occupied")
    runner = pr.PlaybookRunner()
    runner._persist_run = MagicMock()
    runner._init_kube_manager = MagicMock()

    with pytest.raises(HTTPException) as caught:
        runner.run(SimpleNamespace(project=object()), "", "new", "tenant-a", "user")

    assert caught.value.status_code == 503
    assert caught.value.headers == {"Retry-After": "5"}
    assert caught.value.detail["retryable"] is True
    runner._init_kube_manager.assert_not_called()
    runner._persist_run.assert_not_called()


def test_submission_validation_failure_releases_admission(pools, lease_store):
    monitor, _ = pools
    result = pr.PlaybookRunner().run(SimpleNamespace(project=None), "", "new", "tenant-a", "user")
    assert not result.success
    assert lease_store == {}
    assert monitor.reserve("tenant-a", "next") is not None


def test_launch_overrides_pass_through_the_admission_wrappers(pools, lease_store):
    from tenant.services.run_overrides import RunOverrides

    runner = pr.PlaybookRunner()
    result = runner.run(
        SimpleNamespace(project=None), "", "new", "tenant-a", "user", launch=RunOverrides(limit="x")
    )

    assert result.message == "Missing associated project"
    assert runner._launch == RunOverrides(limit="x")


def test_pending_claim_is_renewed_and_duplicate_adoption_is_rejected(pools, lease_store):
    monitor, _ = pools
    reservation = monitor.reserve("tenant-a", "pending")
    replica = BoundedWorkPool(1, "test-replica", leases=True)
    try:
        monitor.renew()
        assert reservation.active()
        assert replica.reserve("tenant-a", "pending") is None
        # Identically named jobs in different namespaces have distinct ownership.
        assert replica.reserve("tenant-b", "pending") is not None
    finally:
        replica.shutdown()


def test_expired_owner_cannot_renew_or_clear_successor_claim(pools, lease_store):
    monitor, _ = pools
    old = monitor.reserve("tenant-a", "job")
    lease_store.clear()  # elapsed Redis TTL / monitoring process paused
    replica = BoundedWorkPool(1, "test-successor", leases=True)
    try:
        successor = replica.reserve("tenant-a", "job")
        assert successor.owner != old.owner
        assert not old.active()
        old.release()
        assert successor.active()
        assert lease_store[heartbeat._key("tenant-a", "job")] == successor.owner
    finally:
        replica.shutdown()


def test_monitor_submit_failure_releases_capacity_and_claim(pools, lease_store, monkeypatch):
    monitor, _ = pools
    monkeypatch.setattr(monitor.executor, "submit", MagicMock(side_effect=RuntimeError("shutdown")))
    runner = SimpleNamespace(_kube_manager=object(), _stream_logs=lambda *args: None)
    assert not pr.start_run_monitor("tenant-a", "job", runner=runner)
    assert lease_store == {}
    assert monitor.reserve("tenant-a", "next") is not None


def test_monitor_worker_failure_releases_capacity_and_claim(pools, lease_store):
    monitor, _ = pools

    def fail():
        raise ValueError("monitor failure")

    future = monitor.reserve("tenant-a", "job").submit(fail)
    with pytest.raises(ValueError):
        future.result(timeout=2)
    assert lease_store == {}
    assert monitor.reserve("tenant-a", "next") is not None


def test_cleanup_runs_independently_while_monitor_capacity_is_full(pools):
    monitor, cleanup = pools
    gate = Event()
    cleaned = Event()
    try:
        monitor.reserve("tenant-a", "job").submit(gate.wait, 5)
        assert monitor.reserve("tenant-a", "next") is None
        cleanup.reserve("tenant-a", "job").submit(cleaned.set).result(timeout=2)
        assert cleaned.is_set()
    finally:
        gate.set()


def test_cleanup_overload_is_rejected_before_cancellation_write(pools, monkeypatch):
    _, cleanup = pools
    cleanup.reserve("tenant-a", "occupied")
    session = MagicMock()
    monkeypatch.setattr(runner_cancel, "session_scope", session)
    with pytest.raises(HTTPException) as caught:
        pr.PlaybookRunner().cancel("job", "tenant-a")
    assert caught.value.status_code == 503
    assert caught.value.detail["retryable"] is True
    session.assert_not_called()


def test_shutdown_releases_pending_and_running_claims_and_prevents_new_work(
    lease_store,
):
    pool = BoundedWorkPool(2, "test-shutdown", leases=True)
    gate = Event()
    running = pool.reserve("tenant-a", "running")
    pending = pool.reserve("tenant-a", "pending")
    try:
        running.submit(gate.wait, 5)
        pool.shutdown(wait=False)
        assert not running.active()
        assert not pending.active()
        assert lease_store == {}
        assert pool.reserve("tenant-a", "later") is None
    finally:
        gate.set()
        pool.shutdown()


def test_redis_failure_is_fail_closed_and_retains_no_reservations(pools, monkeypatch):
    monitor, _ = pools
    monkeypatch.setattr(
        heartbeat, "get_redis", MagicMock(side_effect=ConnectionError("unavailable"))
    )
    assert monitor.reserve("tenant-a", "job") is None
    assert monitor._reservations == {}


def test_heartbeat_start_failure_releases_claim_and_allows_retry(pools, monkeypatch):
    from tenant.services import monitor_capacity

    monitor, _ = pools
    broken = MagicMock()
    broken.submit.side_effect = RuntimeError("thread unavailable")
    with monkeypatch.context() as patch:
        patch.setattr(monitor_capacity, "ThreadPoolExecutor", lambda **kwargs: broken)
        with pytest.raises(RuntimeError, match="thread unavailable"):
            monitor.reserve("tenant-a", "job")
    assert monitor._reservations == {}
    assert monitor._heartbeat_executor is None
    assert monitor.reserve("tenant-a", "job").active()


def test_heartbeat_thread_renews_before_a_monitor_is_submitted(pools, monkeypatch):
    monitor, _ = pools
    renewed = Event()
    renew = monitor.renew

    def observed_renewal():
        renew()
        renewed.set()

    monkeypatch.setattr(monitor, "renew", observed_renewal)
    reservation = monitor.reserve("tenant-a", "pending")
    monitor._changed.set()
    assert renewed.wait(2)
    assert not reservation.submitted
    assert reservation.active()
