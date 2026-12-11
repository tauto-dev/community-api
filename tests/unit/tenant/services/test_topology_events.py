import asyncio
import inspect
from unittest.mock import Mock

import pytest

from tenant.models.Host import Host
from tenant.models.Run import Run
from tenant.routes.v1.topology import get_topology_events
from tenant.services.run_state import _update_non_terminal_run
from tenant.services.topology_events import (
    TopologyEventBroker,
    install_topology_session_events,
    remove_topology_session_events,
    topology_event_stream,
)

pytestmark = pytest.mark.unit


def test_topology_events_endpoint_is_an_async_generator():
    """FastAPI native SSE requires the path operation itself to be an async
    generator (is_async_gen_callable). A coroutine that returns
    EventSourceResponse(...) 500s in iterate_in_threadpool with
    "'coroutine' object is not iterable".
    """
    assert inspect.isasyncgenfunction(get_topology_events)


@pytest.fixture
def topology_session_events():
    install_topology_session_events()
    yield
    remove_topology_session_events()


class _FakePubSub:
    def __init__(self):
        self.unsubscribed = False
        self.closed = False

    async def punsubscribe(self, channel: str) -> None:
        assert channel == "topology:*"
        self.unsubscribed = True

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_broker_fans_out_by_namespace_and_coalesces_slow_clients():
    broker = TopologyEventBroker()
    alpha = broker.subscribe("alpha")
    beta = broker.subscribe("beta")

    broker.dispatch("alpha")
    broker.dispatch("alpha")

    assert await asyncio.wait_for(alpha.get(), timeout=0.1) == "topology_changed"
    assert alpha.empty()
    assert beta.empty()

    broker.unsubscribe("alpha", alpha)
    broker.unsubscribe("beta", beta)
    assert broker.connection_count == 0


@pytest.mark.asyncio
async def test_broker_closes_pubsub_when_stopped():
    broker = TopologyEventBroker()
    pubsub = _FakePubSub()
    broker._pubsub = pubsub

    await broker.stop()

    assert pubsub.unsubscribed is True
    assert pubsub.closed is True


@pytest.mark.asyncio
async def test_event_stream_emits_invalidations_and_cleans_up_subscriber():
    broker = TopologyEventBroker()
    stream = topology_event_stream("alpha", broker=broker, heartbeat_seconds=1)

    next_event = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    broker.dispatch("alpha")

    event = await asyncio.wait_for(next_event, timeout=0.1)
    assert event.event == "topology_changed"
    assert event.data == "topology_changed"

    await stream.aclose()
    assert broker.connection_count == 0


@pytest.mark.asyncio
async def test_event_stream_sends_heartbeat_comments():
    broker = TopologyEventBroker()
    stream = topology_event_stream("alpha", broker=broker, heartbeat_seconds=0.01)

    event = await asyncio.wait_for(anext(stream), timeout=0.1)

    assert event.comment == "keepalive"
    await stream.aclose()


def test_relevant_model_change_publishes_only_after_commit(
    tenant_db, monkeypatch, topology_session_events
):
    publish = Mock()
    monkeypatch.setattr("tenant.services.topology_events.publish_topology_changed", publish)
    tenant_db.info["database"] = "alpha"

    tenant_db.add(
        Host(
            name="host-1",
            hostname="192.0.2.10",
            ip="192.0.2.10",
            createdBy="tester",
        )
    )
    tenant_db.flush()

    publish.assert_not_called()

    tenant_db.commit()

    publish.assert_called_once_with("alpha")


def test_rollback_discards_pending_topology_event(tenant_db, monkeypatch, topology_session_events):
    publish = Mock()
    monkeypatch.setattr("tenant.services.topology_events.publish_topology_changed", publish)

    tenant_db.add(
        Host(
            name="host-rollback",
            hostname="192.0.2.11",
            ip="192.0.2.11",
            createdBy="tester",
        )
    )
    tenant_db.flush()
    tenant_db.rollback()

    publish.assert_not_called()


def test_bulk_run_status_update_publishes_invalidation(
    tenant_db, monkeypatch, topology_session_events
):
    publish = Mock()
    monkeypatch.setattr("tenant.services.topology_events.publish_topology_changed", publish)
    tenant_db.info["database"] = "alpha"
    tenant_db.add(Run(name="run-1", status="pending", runnedBy="tester"))
    tenant_db.commit()
    publish.reset_mock()

    updated = _update_non_terminal_run(
        tenant_db,
        "run-1",
        {"status": "running"},
    )

    assert updated == 1
    publish.assert_called_once_with("alpha")


def test_run_write_without_status_change_publishes_nothing(
    tenant_db, monkeypatch, topology_session_events
):
    """A log-only rewrite of a still-running run must not invalidate the canvas.

    The monitor rewrites a running run's logs on every poll, always carrying
    the same status. Publishing on those made every connected canvas refetch
    the whole topology every few seconds — exactly the polling SSE replaced.
    """
    publish = Mock()
    monkeypatch.setattr("tenant.services.topology_events.publish_topology_changed", publish)
    tenant_db.info["database"] = "alpha"
    tenant_db.add(Run(name="run-2", status="running", runnedBy="tester"))
    tenant_db.commit()
    publish.reset_mock()

    updated = _update_non_terminal_run(
        tenant_db,
        "run-2",
        {"status": "running", "stackTrace": "more log output"},
        notify=False,
    )

    assert updated == 1
    publish.assert_not_called()
