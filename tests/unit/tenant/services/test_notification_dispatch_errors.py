"""Notifications run on an executor whose future nobody reads, so an error
outside the per-target loop has to be logged by the task itself.

The task is called directly: the suite's conftest replaces
``notify_run_finished`` with a recorder.
"""

import pytest

from tenant.services import run_notifications

pytestmark = pytest.mark.unit


def test_a_dispatch_failure_is_logged_not_lost(mocker):
    mocker.patch.object(run_notifications, "_send_all", side_effect=RuntimeError("tenant db down"))
    logger = mocker.patch.object(run_notifications, "logger")

    run_notifications._send_all_logged("teamone", "run-1")

    logger.exception.assert_called_once()
    assert logger.exception.call_args.kwargs == {"namespace": "teamone", "run": "run-1"}
