"""A run whose timing cannot be parsed ends with no playbook duration, and a
run with no playbook duration is not billed. That must be countable, and must
not throw away a duration already measured while the run was live."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from tenant.services import run_log_parsing

pytestmark = pytest.mark.unit


def _failing_run(mocker, **fields):
    mocker.patch.object(
        run_log_parsing, "_parse_playbook_duration", side_effect=ValueError("bad log")
    )
    started = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    return SimpleNamespace(name="run-1", started_at=started, runnedAt=started, **fields)


def test_a_timing_parse_failure_is_counted(mocker):
    counter = mocker.patch("shared.observability.metrics.counter")
    run = _failing_run(mocker)

    values = run_log_parsing._completion_metadata(run, datetime(2026, 11, 1, 10, 5, tzinfo=UTC))

    assert values["finished_at"] is not None
    assert counter.call_args.args[0] == "tauto_run_timing_metadata_failures_total"
    counter.return_value.add.assert_called_once_with(1)


def test_a_timing_parse_failure_keeps_the_duration_measured_live(mocker):
    mocker.patch("shared.observability.metrics.counter")
    run = _failing_run(mocker, playbook_duration_seconds=42.0)

    values = run_log_parsing._completion_metadata(run, datetime(2026, 11, 1, 10, 5, tzinfo=UTC))

    assert values["playbook_duration_seconds"] == 42.0
