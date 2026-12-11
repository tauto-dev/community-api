"""Cross-replica topology invalidations and per-worker SSE fan-out."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Final

from fastapi.sse import ServerSentEvent
from redis import RedisError
from redis.asyncio import Redis as AsyncRedis
from redis.asyncio.client import PubSub
from sqlalchemy import event, inspect
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from shared.cache.client import get_redis, get_redis_config, get_redis_url
from shared.observability.logging import get_logger
from tenant.models.ConnectedNetwork import ConnectedNetwork
from tenant.models.Host import Host
from tenant.models.Inventory import Inventory
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.models.Workflow import Workflow

logger = get_logger(__name__)

TOPOLOGY_CHANNEL_PATTERN: Final = "topology:*"
TOPOLOGY_EVENT: Final = "topology_changed"
_PENDING_EVENT: Final = "topology_event_pending"

_TRACKED_ATTRIBUTES: Final[dict[type, frozenset[str]]] = {
    Host: frozenset({"id", "name", "hostname", "ip"}),
    Inventory: frozenset({"id", "name", "description", "hosts"}),
    Play: frozenset(
        {"id", "name", "description", "inventory_id", "inventory", "connected_network_id"}
    ),
    ConnectedNetwork: frozenset({"id", "name", "type"}),
    Run: frozenset({"id", "name", "play_id", "play", "status", "runnedAt", "runnedBy"}),
    # A workflow's steps decide its play links on the canvas (its runs publish on their own).
    Workflow: frozenset({"id", "name", "graph"}),
}

_session_events_installed = False


def topology_channel(namespace: str) -> str:
    return f"topology:{namespace}"


def publish_topology_changed(namespace: str) -> None:
    """Publish an advisory invalidation without affecting committed domain data."""
    try:
        get_redis().publish(topology_channel(namespace), TOPOLOGY_EVENT)
    except RedisError as exc:
        logger.warning(
            "Topology invalidation publish failed",
            namespace=namespace,
            error=str(exc),
        )


def mark_topology_changed(session: Session) -> None:
    """Mark a transaction for publication after its next successful commit."""
    session.info[_PENDING_EVENT] = True


def _has_tracked_changes(instance: object) -> bool:
    tracked = _TRACKED_ATTRIBUTES.get(type(instance))
    if tracked is None:
        return False
    state = inspect(instance, raiseerr=False)
    if state is None:
        return False
    return any(name in state.attrs and state.attrs[name].history.has_changes() for name in tracked)


def _collect_topology_changes(session: Session, _flush_context: object, _instances: object) -> None:
    if any(type(instance) in _TRACKED_ATTRIBUTES for instance in session.new):
        mark_topology_changed(session)
        return
    if any(type(instance) in _TRACKED_ATTRIBUTES for instance in session.deleted):
        mark_topology_changed(session)
        return
    if any(_has_tracked_changes(instance) for instance in session.dirty):
        mark_topology_changed(session)


def _publish_committed_topology_change(session: Session) -> None:
    if not session.info.pop(_PENDING_EVENT, False):
        return
    bind = session.get_bind()
    engine: Engine = bind.engine if isinstance(bind, Connection) else bind
    namespace = session.info.get("database") or engine.url.database
    if namespace:
        publish_topology_changed(namespace)


def _discard_pending_topology_change(session: Session) -> None:
    session.info.pop(_PENDING_EVENT, None)


def install_topology_session_events() -> None:
    """Install process-wide SQLAlchemy hooks once per API worker."""
    global _session_events_installed
    if _session_events_installed:
        return
    event.listen(Session, "before_flush", _collect_topology_changes)
    event.listen(Session, "after_commit", _publish_committed_topology_change)
    event.listen(Session, "after_rollback", _discard_pending_topology_change)
    _session_events_installed = True


def remove_topology_session_events() -> None:
    """Remove hooks, primarily for isolated tests and application teardown."""
    global _session_events_installed
    if not _session_events_installed:
        return
    event.remove(Session, "before_flush", _collect_topology_changes)
    event.remove(Session, "after_commit", _publish_committed_topology_change)
    event.remove(Session, "after_rollback", _discard_pending_topology_change)
    _session_events_installed = False


class TopologyEventBroker:
    """One Redis pattern subscription with bounded local fan-out per worker.

    A subscriber key is the channel minus *prefix* (a namespace for topology,
    ``{namespace}:{run}`` for run logs). Each subscriber queue holds one
    message: a newer one replaces it, so a slow client only misses messages
    that the latest one makes stale.
    """

    def __init__(
        self,
        pattern: str = TOPOLOGY_CHANNEL_PATTERN,
        prefix: str = "topology:",
        name: str = "topology",
    ) -> None:
        self._pattern = pattern
        self._prefix = prefix
        self._name = name
        self._subscribers: dict[str, set[asyncio.Queue[str]]] = defaultdict(set)
        self._task: asyncio.Task[None] | None = None
        self._client: AsyncRedis | None = None
        self._pubsub: PubSub | None = None
        self._stopping = asyncio.Event()

    @property
    def connection_count(self) -> int:
        return sum(len(queues) for queues in self._subscribers.values())

    def subscribe(self, namespace: str) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        self._subscribers[namespace].add(queue)
        return queue

    def unsubscribe(self, namespace: str, queue: asyncio.Queue[str]) -> None:
        subscribers = self._subscribers.get(namespace)
        if not subscribers:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(namespace, None)

    def dispatch(self, key: str, message: str = TOPOLOGY_EVENT) -> None:
        for queue in tuple(self._subscribers.get(key, ())):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(message)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping.clear()
            self._task = asyncio.create_task(
                self._listen(),
                name=f"{self._name}-event-subscriber",
            )

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self._close_redis()
        self._subscribers.clear()

    async def _listen(self) -> None:
        retry_delay = 1.0
        while not self._stopping.is_set():
            try:
                config = get_redis_config()
                self._client = AsyncRedis.from_url(
                    get_redis_url(),
                    max_connections=max(2, min(config["max_connections"], 10)),
                    socket_connect_timeout=config["socket_connect_timeout"],
                    socket_keepalive=True,
                    health_check_interval=config["health_check_interval"],
                    decode_responses=True,
                )
                pubsub = self._client.pubsub(ignore_subscribe_messages=True)
                self._pubsub = pubsub
                await pubsub.psubscribe(self._pattern)
                retry_delay = 1.0

                while not self._stopping.is_set():
                    message = await pubsub.get_message(timeout=1.0)
                    if not message or message.get("type") != "pmessage":
                        continue
                    channel = message.get("channel")
                    if isinstance(channel, str) and channel.startswith(self._prefix):
                        data = message.get("data")
                        self.dispatch(
                            channel.removeprefix(self._prefix),
                            data if isinstance(data, str) and data else TOPOLOGY_EVENT,
                        )
            except asyncio.CancelledError:
                raise
            except (RedisError, OSError) as exc:
                logger.warning(
                    "Topology event subscription unavailable",
                    broker=self._name,
                    error=str(exc),
                    retry_delay=retry_delay,
                )
                await self._close_redis()
                try:
                    await asyncio.wait_for(self._stopping.wait(), timeout=retry_delay)
                except TimeoutError:
                    retry_delay = min(retry_delay * 2, 30.0)
            finally:
                if self._stopping.is_set():
                    await self._close_redis()

    async def _close_redis(self) -> None:
        pubsub, self._pubsub = self._pubsub, None
        client, self._client = self._client, None
        if pubsub is not None:
            try:
                await pubsub.punsubscribe(self._pattern)
                await pubsub.aclose()
            except RedisError as exc:
                logger.warning("Topology Pub/Sub cleanup failed", error=str(exc))
        if client is not None:
            try:
                await client.aclose()
            except RedisError as exc:
                logger.warning("Topology Redis client cleanup failed", error=str(exc))


topology_event_broker = TopologyEventBroker()


async def topology_event_stream(
    namespace: str,
    *,
    broker: TopologyEventBroker = topology_event_broker,
    heartbeat_seconds: float = 15.0,
) -> AsyncIterator[ServerSentEvent]:
    """Yield invalidations and heartbeats until the HTTP client disconnects."""
    queue = broker.subscribe(namespace)
    try:
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                yield ServerSentEvent(data=message, event=TOPOLOGY_EVENT)
            except TimeoutError:
                yield ServerSentEvent(comment="keepalive")
    finally:
        broker.unsubscribe(namespace, queue)
