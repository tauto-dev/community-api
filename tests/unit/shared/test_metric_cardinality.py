"""Run metrics must plateau with tenant churn: the namespace label is dropped (both editions)."""

import gc

import pytest

pytestmark = pytest.mark.unit


def test_runs_counter_drops_namespace_and_plateaus(metrics, points):
    provider, readers = metrics
    runs = provider.get_meter("tauto").create_counter("tauto_runs_total")
    for batch in range(3):
        for index in range(100):
            namespace = f"tenant-{batch}-{index}"
            runs.add(1, {"namespace": namespace, "action": "started"})
            runs.add(1, {"namespace": namespace, "action": "cancelled"})
        gc.collect()
        for reader in readers:
            run_points = points(reader, "tauto_runs_total")
            assert len(run_points) == 2
            assert {tuple(point.attributes) for point in run_points} == {("action",)}
            assert sorted(point.value for point in run_points) == [100 * (batch + 1)] * 2
