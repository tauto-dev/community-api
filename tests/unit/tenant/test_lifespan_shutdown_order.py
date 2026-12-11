"""Tenant shutdown stops workers in reverse start order and runs every stop (core, no cloud)."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from tenant import app as tenant_app

pytestmark = pytest.mark.unit

# Start/stop pairs in the order the lifespan starts them.
PAIRS = [
    ("install_topology_session_events", "remove_topology_session_events"),
    ("start_periodic_reconciler", "stop_periodic_reconciler"),
    ("start_schedule_sweep", "stop_schedule_sweep"),
    ("start_audit_retention", "stop_audit_retention"),
    ("start_engine_sweeper", "stop_engine_sweeper"),
]
LAZY_STOPS = ["shutdown_notifications", "shutdown_workflow_engine", "shutdown_run_monitor_executor"]
BROKERS = ["topology_event_broker", "run_log_event_broker", "workflow_run_event_broker"]
NOOP = [
    "init_telemetry",
    "init_error_tracking",
    "auto_migrate_tenants",
    "configure_auth",
    "verify_ansible_images",
]


async def _run_lifespan(monkeypatch, events, failing=None):
    monkeypatch.setattr(tenant_app, "cloud", None)
    for name in NOOP:
        monkeypatch.setattr(tenant_app, name, lambda *a, **k: None)
    monkeypatch.setattr(tenant_app.DatabaseManager, "require_connection", lambda: "test")

    def record(name):
        def fn(*_a, **_k):
            events.append(name)
            if name == failing:
                raise RuntimeError(name)

        return fn

    for name in [n for pair in PAIRS for n in pair] + LAZY_STOPS:
        monkeypatch.setattr(tenant_app, name, record(name))
    for broker in BROKERS:

        async def stop(_b=broker):
            events.append(f"{_b}.stop")

        monkeypatch.setattr(tenant_app, broker, SimpleNamespace(start=lambda: None, stop=stop))

    @asynccontextmanager
    async def run():
        yield

    app = SimpleNamespace(state=SimpleNamespace(mcp_session_manager=SimpleNamespace(run=run)))
    async with tenant_app.lifespan(app):
        events.append("serving")


async def test_stops_run_in_reverse_start_order(monkeypatch):
    events: list[str] = []
    await _run_lifespan(monkeypatch, events)

    stopped = events[events.index("serving") + 1 :]
    stops = [stop for _, stop in PAIRS]
    assert [e for e in stopped if e in stops] == stops[::-1]
    # Lazily started workers are registered first, so they stop last.
    assert stopped[-len(LAZY_STOPS) :] == LAZY_STOPS[::-1]


async def test_a_failing_stop_does_not_skip_the_others(monkeypatch):
    events: list[str] = []
    with pytest.raises(RuntimeError, match="stop_periodic_reconciler"):
        await _run_lifespan(monkeypatch, events, failing="stop_periodic_reconciler")

    stopped = events[events.index("serving") + 1 :]
    expected = [stop for _, stop in PAIRS] + LAZY_STOPS + [f"{b}.stop" for b in BROKERS]
    assert sorted(stopped) == sorted(expected)
