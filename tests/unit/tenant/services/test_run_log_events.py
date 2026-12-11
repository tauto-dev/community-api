"""Live run logs over SSE: what is published, and when a stream ends."""

import asyncio
import inspect
from unittest.mock import MagicMock

import pytest

from tenant.routes.v1.run_logs import get_run_log_events
from tenant.services import run_state
from tenant.services.run_log_events import run_log_event_stream
from tenant.services.topology_events import TopologyEventBroker

pytestmark = pytest.mark.unit


def _broker():
    return TopologyEventBroker(pattern="run_logs:*", prefix="run_logs:", name="test")


def test_endpoint_is_an_async_generator():
    assert inspect.isasyncgenfunction(get_run_log_events)


@pytest.mark.asyncio
async def test_stream_sends_the_status_then_each_change_until_the_run_ends():
    broker = _broker()
    stream = run_log_event_stream("ns", "job-1", lambda: "running", broker=broker)

    first = await asyncio.wait_for(anext(stream), timeout=1)
    assert (first.event, first.data) == ("run_changed", "running")

    broker.dispatch("ns:job-1", "running")
    broker.dispatch("ns:job-1", "succeeded")  # replaces the unread "running"
    second = await asyncio.wait_for(anext(stream), timeout=1)
    assert second.data == "succeeded"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert broker.connection_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "data"), [("failed", "failed"), (None, "missing")])
async def test_a_finished_or_unknown_run_ends_the_stream_at_once(status, data):
    events = [
        e async for e in run_log_event_stream("ns", "job-1", lambda: status, broker=_broker())
    ]

    assert [e.data for e in events] == [data]


@pytest.mark.asyncio
async def test_other_runs_events_are_not_delivered():
    broker = _broker()
    stream = run_log_event_stream(
        "ns", "job-1", lambda: "running", broker=broker, heartbeat_seconds=0.01
    )
    await anext(stream)

    broker.dispatch("ns:job-2", "succeeded")

    assert (await asyncio.wait_for(anext(stream), timeout=1)).comment == "keepalive"
    await stream.aclose()


def test_live_state_publishes_only_when_the_log_or_status_changed(monkeypatch):
    stored: dict[str, bytes] = {}
    redis = MagicMock()

    def fake_set(key, value, ex=None, get=False):
        old = stored.get(key)
        stored[key] = value
        return old if get else True

    redis.set.side_effect = fake_set
    monkeypatch.setattr(run_state, "get_redis", lambda: redis)
    published = []
    monkeypatch.setattr(
        run_state, "publish_run_changed", lambda ns, job, status: published.append(status)
    )

    run_state.write_live_state("ns", "job-1", "line 1", "running")
    run_state.write_live_state("ns", "job-1", "line 1", "running")  # a poll with nothing new
    run_state.write_live_state("ns", "job-1", "line 1\nline 2", "running")
    run_state.write_live_state("ns", "job-1", "line 1\nline 2", "succeeded")

    assert published == ["running", "running", "succeeded"]
