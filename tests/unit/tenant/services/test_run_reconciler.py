from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared.database import DatabaseManager
from tenant.services import run_reconcile_failures, run_reconcile_pass
from tenant.services import run_reconciler as rr
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_termination import (
    TerminationReason,
    build_termination_notice,
    build_timeout_notice,
)
from tenant.services.runner_types import RunTarget

pytestmark = pytest.mark.unit


@contextmanager
def _session_ctx(session):
    yield session


def test_mark_run_failed_prefers_cached_logs_and_persists_failure(mocker, mock_redis):
    run = SimpleNamespace(id=1, status="running", stackTrace="db logs", execution_target=None)
    query = MagicMock()
    query.options.return_value = query
    query.filter_by.return_value.first.return_value = run
    session = MagicMock()
    session.query.return_value = query

    mock_redis._store["tauto:run_logs:tenant-a:job-1"] = b"cached logs"
    mocker.patch.object(run_reconcile_failures, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(run_reconcile_failures, "run_tail", return_value=("db logs", False))
    mocker.patch("shared.cache.client.get_redis", return_value=mock_redis)
    persist = mocker.patch.object(run_reconcile_failures, "persist_run_state")

    revoke = mocker.patch.object(PlaybookRunner, "_revoke_vpn_key")
    mocker.patch("tenant.services.runner_cluster.claim_run_monitor", return_value=False)
    cleanup = mocker.patch.object(PlaybookRunner, "_cleanup_resources")

    run_reconcile_failures._mark_run_failed("tenant-a", "job-1", "[timeout]")

    persist.assert_called_once_with(
        "tenant-a",
        "job-1",
        "cached logs\n[timeout]",
        "failed",
        finished_at=None,
        termination_reason=None,
        preserve_logs=True,
    )
    # A force-failed run still tears down its VPN node/credential — the monitor
    # thread's finally-block never ran for it.
    revoke.assert_called_once_with("job-1", "tenant-a", None, None, None)
    # A live monitor holds the claim: it deletes the Kubernetes objects itself.
    cleanup.assert_not_called()


def test_mark_run_failed_does_not_break_when_vpn_cleanup_raises(mocker, mock_redis):
    run = SimpleNamespace(id=1, status="running", stackTrace="db logs", execution_target=None)
    query = MagicMock()
    query.options.return_value = query
    query.filter_by.return_value.first.return_value = run
    session = MagicMock()
    session.query.return_value = query

    mocker.patch.object(run_reconcile_failures, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(run_reconcile_failures, "run_tail", return_value=("db logs", False))
    mocker.patch("shared.cache.client.get_redis", return_value=mock_redis)
    mocker.patch.object(run_reconcile_failures, "persist_run_state")
    mocker.patch.object(
        PlaybookRunner, "_revoke_vpn_key", side_effect=RuntimeError("tailscale down")
    )
    mocker.patch("tenant.services.runner_cluster.claim_run_monitor", return_value=False)

    run_reconcile_failures._mark_run_failed("tenant-a", "job-1", "[timeout]")  # must not raise


def test_force_failed_run_without_monitor_is_fully_cleaned_on_its_cluster(mocker, mock_redis):
    """Nobody else will ever clean a run the reconciler fails with no live
    monitor: its Job, Secrets (VPN config) and VPN key go here, on the cluster
    it actually ran on."""
    run = SimpleNamespace(
        id=1,
        status="running",
        stackTrace="",
        execution_target="customer",
        runner_id=3,
        runner_name="eu-west",
    )
    query = MagicMock()
    query.options.return_value = query
    query.filter_by.return_value.first.return_value = run
    session = MagicMock()
    session.query.return_value = query
    mocker.patch.object(run_reconcile_failures, "session_scope", return_value=_session_ctx(session))
    mocker.patch.object(run_reconcile_failures, "run_tail", return_value=("", False))
    mocker.patch("shared.cache.client.get_redis", return_value=mock_redis)
    mocker.patch.object(run_reconcile_failures, "persist_run_state")
    mocker.patch("tenant.services.runner_cluster.claim_run_monitor", return_value=True)
    clear = mocker.patch("tenant.services.runner_cluster.clear_run_monitor")
    kube = object()
    init = mocker.patch.object(PlaybookRunner, "_init_kube_manager", return_value=kube)
    cleanup = mocker.patch.object(PlaybookRunner, "_cleanup_resources", side_effect=RuntimeError)

    run_reconcile_failures._mark_run_failed("tenant-a", "job-1", "[gone]")  # must not raise

    init.assert_called_once_with("tenant-a", RunTarget("customer", 3, "eu-west"))
    cleanup.assert_called_once_with("job-1", "tenant-a")
    clear.assert_called_once()


def test_a_run_past_its_deadline_is_failed_without_asking_the_cluster(mocker):
    """The time check is pure SQL, so an already-expired run never costs a
    Kubernetes call — that is what keeps the every-60s tick cheap."""
    old = datetime.now(UTC) - timedelta(seconds=4000)
    mark_failed = mocker.patch.object(run_reconcile_failures, "_mark_run_failed")
    mocker.patch.object(
        run_reconcile_pass,
        "_get_non_terminal_runs",
        return_value=[{"name": "job-1", "status": "running", "runnedAt": old}],
    )
    resolve = mocker.patch.object(PlaybookRunner, "_resolve_kube_client")

    fixed = run_reconcile_pass.reconcile_namespace(
        "tenant-a", now=datetime.now(UTC), max_exec=3600, queue_max=600, check_cluster=True
    )

    assert fixed == 1
    mark_failed.assert_called_once_with(
        "tenant-a",
        "job-1",
        build_timeout_notice(TerminationReason.EXECUTION_TIMEOUT, 3600),
        finished_at=old + timedelta(seconds=3600),
        reason_code=TerminationReason.EXECUTION_TIMEOUT,
    )
    resolve.assert_not_called()


def test_a_run_whose_kubernetes_job_vanished_is_failed(mocker):
    """Still inside its deadline, so only the cluster pass can catch it —
    deleted jobs and TTL cleanup would otherwise sit until the timeout cap."""
    recent = datetime.now(UTC) - timedelta(seconds=30)
    mark_failed = mocker.patch.object(run_reconcile_failures, "_mark_run_failed")
    mocker.patch.object(
        run_reconcile_pass,
        "_get_non_terminal_runs",
        return_value=[{"name": "job-2", "status": "running", "runnedAt": recent}],
    )
    mocker.patch.object(PlaybookRunner, "_resolve_kube_client", return_value=object())
    kube = MagicMock()
    kube.does_job_exist.return_value = (False, "missing", 404)
    mocker.patch.object(run_reconcile_pass, "KubernetesManager", return_value=kube)

    fixed = run_reconcile_pass.reconcile_namespace(
        "tenant-a", now=datetime.now(UTC), max_exec=3600, queue_max=600, check_cluster=True
    )

    assert fixed == 1
    mark_failed.assert_called_once_with(
        "tenant-a",
        "job-2",
        build_termination_notice(
            TerminationReason.JOB_VANISHED,
            "The Kubernetes job no longer exists on the cluster.",
        ),
        reason_code=TerminationReason.JOB_VANISHED,
    )


def test_the_cluster_pass_is_skipped_when_not_due(mocker):
    """`check_cluster=False` is the every-tick cheap path: a live run must not
    cost a Kubernetes call on the 60s cadence, only on the 300s one."""
    recent = datetime.now(UTC) - timedelta(seconds=30)
    mocker.patch.object(run_reconcile_failures, "_mark_run_failed")
    mocker.patch.object(
        run_reconcile_pass,
        "_get_non_terminal_runs",
        return_value=[{"name": "job-3", "status": "running", "runnedAt": recent}],
    )
    resolve = mocker.patch.object(PlaybookRunner, "_resolve_kube_client")

    fixed = run_reconcile_pass.reconcile_namespace(
        "tenant-a", now=datetime.now(UTC), max_exec=3600, queue_max=600, check_cluster=False
    )

    assert fixed == 0
    resolve.assert_not_called()


def test_fail_orphaned_runs_checks_the_cluster_the_run_executed_on(mocker):
    mark_failed = mocker.patch.object(run_reconcile_failures, "_mark_run_failed")
    resolve = mocker.patch.object(PlaybookRunner, "_resolve_kube_client", return_value=object())
    kube = MagicMock()
    kube.does_job_exist.side_effect = [(True, "", 200), (False, "missing", 404), (True, "", 200)]
    mocker.patch.object(run_reconcile_pass, "KubernetesManager", return_value=kube)
    # Live Jobs' heartbeats are held by a live replica.
    start_monitor = mocker.patch.object(run_reconcile_pass, "start_run_monitor", return_value=False)
    tauto = RunTarget("tauto")
    runner_a = RunTarget("customer", 1, "runner-a")
    runner_b = RunTarget("customer", 2, "runner-b")

    fixed = run_reconcile_pass._fail_orphaned_runs(
        "tenant-a",
        [
            {"name": "job-v", "target": tauto},
            {"name": "job-a", "target": runner_a},
            {"name": "job-b", "target": runner_b},
        ],
    )

    assert fixed == 1
    # Each run is checked on its own runner, not just "some customer cluster".
    assert resolve.call_args_list == [
        mocker.call("tenant-a", tauto),
        mocker.call("tenant-a", runner_a),
        mocker.call("tenant-a", runner_b),
    ]
    mark_failed.assert_called_once_with(
        "tenant-a",
        "job-a",
        build_termination_notice(
            TerminationReason.JOB_VANISHED,
            "The Kubernetes job no longer exists on the cluster.",
        ),
        reason_code=TerminationReason.JOB_VANISHED,
    )
    assert [c.args for c in start_monitor.call_args_list] == [
        ("tenant-a", "job-v"),
        ("tenant-a", "job-b"),
    ]


def test_start_periodic_reconciler_is_idempotent(mocker):
    future = MagicMock()
    future.done.return_value = False
    executor = MagicMock()
    mocker.patch.object(rr, "_reconciler_future", future)
    mocker.patch.object(rr, "_reconciler_executor", executor)

    rr.start_periodic_reconciler()

    executor.submit.assert_not_called()


def test_the_guard_sweeps_before_its_first_wait(mocker):
    """A restart must not add a full interval before stale runs are found.

    This used to be a separate `reconcile_stale_runs()` call in the tenant
    lifespan, which ran unlocked on *every* replica's boot — N replicas
    sweeping every tenant DB and the Kubernetes API at once — and raised
    `RuntimeError` on failure, so one unreachable cluster crash-looped the
    fleet. Folding it into the guard's first tick keeps the promptness and
    drops both problems, but only if the sweep really precedes the wait.
    """
    swept: list[str] = []
    mocker.patch.object(rr, "_discover_tenant_namespaces", side_effect=lambda: swept.append("x"))
    mocker.patch.object(rr, "claim_each", lambda _db, items, _key_for: iter(list(items or [])))
    mocker.patch.object(rr._stop_event, "is_set", return_value=False)

    def _wait(_timeout):
        assert swept == ["x"], "the guard waited an interval before its first sweep"
        return True  # stop after the first tick

    mocker.patch.object(rr._stop_event, "wait", _wait)

    rr._periodic_time_guard()

    assert swept == ["x"]


def test_namespaces_are_claimed_one_key_each():
    """Per-namespace keys are what let replicas split the tenant list.

    Under the old single sweep-wide lock the winner walked every tenant DB and
    every cluster alone while the other replicas skipped the tick entirely, so
    reconciliation throughput never grew with the fleet.
    """
    keys = [run_reconcile_pass._namespace_lock_name(f"ns{i}") for i in range(3)]

    assert keys == [
        "tenant:run-reconciler:ns0",
        "tenant:run-reconciler:ns1",
        "tenant:run-reconciler:ns2",
    ]


def test_a_queued_run_is_failed_on_the_short_queue_deadline(mocker):
    """A pod that never schedules holds "pending" while executing nothing.

    Bounding it by JOB_MAX_EXECUTION_TIME means an hour of a run reading as
    live with no playbook behind it, so "pending" gets its own, much shorter
    deadline.
    """
    queued_at = datetime.now(UTC) - timedelta(seconds=900)
    mark_failed = mocker.patch.object(run_reconcile_failures, "_mark_run_failed")
    mocker.patch.object(
        run_reconcile_pass,
        "_get_non_terminal_runs",
        return_value=[{"name": "job-q", "status": "pending", "runnedAt": queued_at}],
    )

    fixed = run_reconcile_pass.reconcile_namespace(
        "tenant-a", now=datetime.now(UTC), max_exec=3600, queue_max=600, check_cluster=False
    )

    assert fixed == 1
    mark_failed.assert_called_once_with(
        "tenant-a",
        "job-q",
        build_timeout_notice(TerminationReason.QUEUE_TIMEOUT, 600),
        finished_at=queued_at + timedelta(seconds=600),
        reason_code=TerminationReason.QUEUE_TIMEOUT,
    )


def test_an_executing_run_is_not_held_to_the_queue_deadline(mocker):
    """The short deadline applies only while nothing is executing."""
    started = datetime.now(UTC) - timedelta(seconds=900)
    mark_failed = mocker.patch.object(run_reconcile_failures, "_mark_run_failed")
    mocker.patch.object(
        run_reconcile_pass,
        "_get_non_terminal_runs",
        return_value=[{"name": "job-r", "status": "running", "runnedAt": started}],
    )

    fixed = run_reconcile_pass.reconcile_namespace(
        "tenant-a", now=datetime.now(UTC), max_exec=3600, queue_max=600, check_cluster=False
    )

    assert fixed == 0
    mark_failed.assert_not_called()


def test_a_run_stuck_at_an_unrecognised_status_is_still_bounded(mocker):
    """Pod phase `Unknown` normalises to the literal "unknown", which is not
    terminal. Selecting non-terminal runs by inclusion ("running"/"pending")
    made such a run invisible to every pass here — it outlived the deadline
    forever. The deadline must apply whatever the status says."""
    old = datetime.now(UTC) - timedelta(seconds=4000)
    mark_failed = mocker.patch.object(run_reconcile_failures, "_mark_run_failed")
    mocker.patch.object(
        run_reconcile_pass,
        "_get_non_terminal_runs",
        return_value=[{"name": "job-u", "status": "unknown", "runnedAt": old}],
    )

    fixed = run_reconcile_pass.reconcile_namespace(
        "tenant-a", now=datetime.now(UTC), max_exec=3600, queue_max=600, check_cluster=False
    )

    assert fixed == 1
    assert mark_failed.call_args.kwargs["reason_code"] is TerminationReason.EXECUTION_TIMEOUT


def test_the_non_terminal_query_excludes_terminal_statuses(mocker):
    """The query must mirror `_update_non_terminal_run`'s exclusion, not
    re-list the non-terminal statuses it happens to know about today."""
    session = MagicMock()
    mocker.patch.object(DatabaseManager, "database_exists", return_value=True)
    mocker.patch.object(
        run_reconcile_pass, "background_session_scope", return_value=_session_ctx(session)
    )
    session.query.return_value.filter.return_value.all.return_value = []

    run_reconcile_pass._get_non_terminal_runs("tenant-a")

    clause = str(session.query.return_value.filter.call_args.args[0])
    assert "NOT IN" in clause.upper()


def test_a_kubernetes_api_error_is_not_treated_as_a_missing_job(mocker):
    """`does_job_exist` reports False for ANY ApiException, so a 403/500 during
    a cluster blip would otherwise force-fail every live run at once."""
    mark_failed = mocker.patch.object(run_reconcile_failures, "_mark_run_failed")
    mocker.patch.object(PlaybookRunner, "_resolve_kube_client", return_value=object())
    kube = MagicMock()
    kube.does_job_exist.return_value = (False, "internal error", 500)
    mocker.patch.object(run_reconcile_pass, "KubernetesManager", return_value=kube)
    adopt = mocker.patch.object(run_reconcile_pass, "_adopt_if_unmonitored")

    fixed = run_reconcile_pass._fail_orphaned_runs(
        "tenant-a", [{"name": "job-e", "execution_target": "tauto"}]
    )

    assert fixed == 0
    mark_failed.assert_not_called()
    adopt.assert_not_called()
