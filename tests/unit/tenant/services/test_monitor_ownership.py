from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tenant.services import playbook_runner as pr
from tenant.services import runner_monitor

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("loss_point", ["before_poll", "after_poll", "poll_error"])
def test_lost_monitor_never_persists_or_deletes_successor_job(monkeypatch, loss_point):
    alive = [loss_point != "before_poll"]
    runner = pr.PlaybookRunner()
    runner._monitor_reservation = SimpleNamespace(active=lambda: alive[0])
    runner._kube_manager = MagicMock()
    runner._cleanup_resources = MagicMock()
    persist = MagicMock()
    capture = MagicMock()
    monkeypatch.setattr(runner_monitor, "persist_run_state", persist)
    monkeypatch.setattr(runner_monitor, "capture_observation", capture)
    monkeypatch.setattr(runner_monitor.time, "sleep", lambda seconds: None)
    redis = MagicMock()
    redis.get.return_value = None
    monkeypatch.setattr(runner_monitor, "get_redis", lambda: redis)
    monkeypatch.setattr(
        runner_monitor, "session_scope", MagicMock(side_effect=RuntimeError("unexpected DB"))
    )

    def observation(*args):
        alive[0] = False
        if loss_point == "poll_error":
            raise RuntimeError("in-flight request failed after ownership loss")
        return SimpleNamespace(pod_name="pod", phase="Running", terminal=False)

    runner._kube_manager.get_job_observation.side_effect = observation
    runner._stream_logs("job", "tenant-a", None, 60)

    persist.assert_not_called()
    capture.assert_not_called()
    runner._cleanup_resources.assert_not_called()
    if loss_point == "before_poll":
        runner._kube_manager.get_job_observation.assert_not_called()
