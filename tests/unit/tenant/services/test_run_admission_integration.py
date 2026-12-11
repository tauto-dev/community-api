from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from tenant.services import playbook_runner as pr
from tenant.services import runner_monitor

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
@pytest.mark.parametrize("route_kind", ["run", "rerun"])
async def test_run_routes_preserve_retryable_admission_error(monkeypatch, route_kind):
    from tenant.routes.v1 import play_actions, run_actions
    from tenant.services import billing_gate, monitor_admission, rerun_resolver

    play = SimpleNamespace(name="play", project=object(), survey=[])
    db = MagicMock()
    db.query.return_value.filter_by.return_value.first.return_value = (
        play if route_kind == "run" else SimpleNamespace(play=play, launch_overrides="")
    )
    module = play_actions if route_kind == "run" else run_actions
    monkeypatch.setattr(play_actions, "get_db_session", lambda namespace: iter([db]))
    monkeypatch.setattr(billing_gate, "ensure_runs_allowed", lambda namespace: None)
    monkeypatch.setattr(rerun_resolver, "resolve_rerun", lambda *args: object())
    monkeypatch.setattr(monitor_admission.MONITORS, "reserve", lambda *args: None)
    event = MagicMock()
    monkeypatch.setattr(module, "record_run_event", event)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(fernet_secret_key="")))
    ctx = SimpleNamespace(namespace="tenant-a", user=SimpleNamespace(name="user"))

    with pytest.raises(HTTPException) as caught:
        if route_kind == "run":
            play_actions.run_play(request, "play", ctx)
        else:
            run_actions.rerun_run(request, "old-run", ctx, db)
    assert caught.value.status_code == 503
    assert caught.value.detail["code"] == "run_capacity_exhausted"
    assert caught.value.detail["retryable"] is True
    assert caught.value.headers["Retry-After"] == "5"
    event.assert_not_called()


def test_monitor_start_failure_does_not_report_success(monkeypatch):
    runner = pr.PlaybookRunner()
    runner._persist_run = MagicMock()
    runner._cleanup_resources = MagicMock()
    runner._kube_manager = MagicMock()
    monkeypatch.setattr(pr, "start_run_monitor", lambda *args, **kwargs: False)
    persist = MagicMock()
    monkeypatch.setattr(runner_monitor, "persist_run_state", persist)

    with pytest.raises(HTTPException) as caught:
        runner._start_log_streaming("job", "tenant-a", "user", object(), 60)
    assert caught.value.status_code == 503
    runner._cleanup_resources.assert_called_once_with("job", "tenant-a")
    assert persist.call_args.args[3] == "failed"


def test_run_persistence_failure_cleans_up_created_job(monkeypatch):
    runner = pr.PlaybookRunner()
    runner._persist_run = MagicMock(side_effect=RuntimeError("database down"))
    runner._cleanup_resources = MagicMock()
    start = MagicMock()
    monkeypatch.setattr(pr, "start_run_monitor", start)

    with pytest.raises(RuntimeError, match="database down"):
        runner._start_log_streaming("job", "tenant-a", "user", object(), 60)
    runner._cleanup_resources.assert_called_once_with("job", "tenant-a")
    start.assert_not_called()


def test_run_persistence_failure_revokes_vpn_from_artifacts(monkeypatch):
    """No Run row exists to look the VPN credential up from — the artifacts
    are the only record of it, so cleanup must use them."""
    runner = pr.PlaybookRunner()
    runner._persist_run = MagicMock(side_effect=RuntimeError("database down"))
    runner._cleanup_with_artifacts = MagicMock()
    monkeypatch.setattr(pr, "start_run_monitor", MagicMock())
    artifacts = object()

    with pytest.raises(RuntimeError):
        runner._start_log_streaming("job", "tenant-a", "user", object(), 60, artifacts=artifacts)
    runner._cleanup_with_artifacts.assert_called_once_with("job", "tenant-a", artifacts)


def test_monitor_can_resolve_pod_without_blocking_submission(monkeypatch):
    runner = pr.PlaybookRunner()
    runner._persist_run = MagicMock()
    runner._kube_manager = MagicMock()
    runner._kube_manager.get_job_name.side_effect = RuntimeError("cluster busy")
    start = MagicMock(return_value=True)
    monkeypatch.setattr(pr, "start_run_monitor", start)

    result = runner._start_log_streaming("job", "tenant-a", "user", object(), 60)
    assert result.success
    assert start.call_args.kwargs.get("pod_name") is None
    runner._kube_manager.get_job_name.assert_not_called()


def test_failed_start_after_lease_loss_does_not_delete_adopted_job(monkeypatch):
    runner = pr.PlaybookRunner()
    runner._persist_run = MagicMock()
    runner._cleanup_resources = MagicMock()
    runner._monitor_reservation = MagicMock()
    runner._monitor_reservation.active.return_value = False
    monkeypatch.setattr(pr, "start_run_monitor", lambda *args, **kwargs: False)
    persist = MagicMock()
    monkeypatch.setattr(runner_monitor, "persist_run_state", persist)

    with pytest.raises(HTTPException):
        runner._start_log_streaming("job", "tenant-a", "user", object(), 60)
    runner._cleanup_resources.assert_not_called()
    persist.assert_not_called()


def test_adopted_monitors_do_not_share_mutable_event_callbacks(monkeypatch):
    from tenant.services import run_reconcile_pass

    manager = SimpleNamespace(event_sink=None, v1=object())
    start = MagicMock(return_value=True)
    monkeypatch.setattr(run_reconcile_pass, "start_run_monitor", start)
    run_reconcile_pass._adopt_if_unmonitored("tenant-a", "first", manager)
    run_reconcile_pass._adopt_if_unmonitored("tenant-a", "second", manager)
    first, second = [call.kwargs["runner"]._kube_manager for call in start.call_args_list]
    first.event_sink = object()
    assert second.event_sink is None
    assert manager.event_sink is None
    assert first.v1 is second.v1
