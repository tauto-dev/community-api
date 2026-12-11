"""Live run logs over SSE: a signal each time a run's live log or status changes.

``write_live_state`` publishes the run's status on ``run_logs:{ns}:{run}``
when its live log or status changed. Each API worker holds one pattern
subscription (``run_log_event_broker``) and fans out to the run's open streams.
An event only says "refetch": the client reads ``GET /runs/{name}/logs``, so
the stream never carries log text and a dropped event costs one refetch.
The stream ends after a terminal status.

# ponytail: signal-only; send byte offsets if the 256 KB refetch per change gets heavy.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Final

from fastapi.sse import ServerSentEvent
from redis import RedisError

from shared.cache.client import get_redis
from shared.observability.logging import get_logger
from tenant.services.topology_events import TopologyEventBroker

logger = get_logger(__name__)

RUN_LOG_EVENT: Final = "run_changed"
# Same as run_state.TERMINAL_STATUSES (not imported: run_state imports this module).
# Workflow runs (same stream, own broker) can also end "denied".
_TERMINAL: Final = ("succeeded", "failed", "cancelled", "denied")
_PREFIX: Final = "run_logs:"

run_log_event_broker = TopologyEventBroker(pattern=f"{_PREFIX}*", prefix=_PREFIX, name="run-log")


def _key(namespace: str, run_name: str) -> str:
    return f"{namespace}:{run_name}"


def publish_run_changed(namespace: str, run_name: str, status: str) -> None:
    """Tell open streams the run changed; best-effort (polling is the fallback)."""
    try:
        get_redis().publish(_PREFIX + _key(namespace, run_name), status)
    except RedisError as exc:
        logger.warning(
            "run_logs.publish_failed", namespace=namespace, run_name=run_name, error=str(exc)
        )


async def run_log_event_stream(
    namespace: str,
    run_name: str,
    current_status: Callable[[], str | None],
    *,
    broker: TopologyEventBroker = run_log_event_broker,
    heartbeat_seconds: float = 15.0,
) -> AsyncIterator[ServerSentEvent]:
    """Yield the run's changes until it ends or the client disconnects.

    Subscribes first and reads the status after, so a run that ends in between
    is not missed. ``current_status`` (sync, run in a thread) gives None when
    the run doesn't exist: the stream then ends at once.
    """
    key = _key(namespace, run_name)
    queue = broker.subscribe(key)
    try:
        status = await asyncio.to_thread(current_status)
        yield ServerSentEvent(data=status or "missing", event=RUN_LOG_EVENT)
        if status is None or status in _TERMINAL:
            return
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
            except TimeoutError:
                yield ServerSentEvent(comment="keepalive")
                continue
            yield ServerSentEvent(data=message, event=RUN_LOG_EVENT)
            if message in _TERMINAL:
                return
    finally:
        broker.unsubscribe(key, queue)
