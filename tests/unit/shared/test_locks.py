"""``claim_each`` partitioning — the property the sweeps depend on.

The background sweeps used to take one advisory lock per pass, which meant the
winning replica did 100% of the work while the other N-1 idled: throughput
never grew with replica count, and a winner dying mid-sweep cost the whole
tick. They now lock per item instead, so what has to hold is that two replicas
walking the same list end up with *disjoint* subsets that together cover it.

Postgres is faked rather than dialled: a shared dict stands in for the server's
session-lock table, which is enough to pin the acquire/skip/release protocol.
The SQL itself is two documented one-liners; the sequencing is what breaks.
"""

import gc

import pytest

from shared.database.locks import claim_each, lock_key

pytestmark = pytest.mark.unit


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class FakeLockServer:
    """The bit of Postgres that matters here: one lock table, many sessions."""

    def __init__(self):
        self.held: dict[int, object] = {}
        self.connections: list[FakeConnection] = []

    def connect(self) -> "FakeConnection":
        conn = FakeConnection(self)
        self.connections.append(conn)
        return conn


class FakeConnection:
    def __init__(self, server: FakeLockServer):
        self.server = server
        self.closed = False

    def execution_options(self, **_kwargs):
        return self

    def execute(self, statement, params):
        sql = str(statement)
        key = params["k"]
        if "pg_try_advisory_lock" in sql:
            owner = self.server.held.get(key)
            if owner is not None and owner is not self:
                return _Result(False)
            self.server.held[key] = self
            return _Result(True)
        if "pg_advisory_unlock" in sql:
            if self.server.held.get(key) is self:
                del self.server.held[key]
            return _Result(True)
        raise AssertionError(f"unexpected statement: {sql}")

    def close(self):
        # A real session releases every lock it still holds when it goes away,
        # which is what stops a crashed replica wedging a key forever.
        for key, owner in list(self.server.held.items()):
            if owner is self:
                del self.server.held[key]
        self.closed = True


@pytest.fixture
def server(mocker) -> FakeLockServer:
    fake = FakeLockServer()
    engine = mocker.MagicMock()
    engine.connect.side_effect = fake.connect
    mocker.patch(
        "shared.database.locks.DatabaseManager.get_lock_engine",
        return_value=engine,
    )
    return fake


ITEMS = [f"ns{i}" for i in range(12)]


def _key_for(item: str) -> str:
    return f"sweep:{item}"


def test_concurrent_replicas_partition_the_list(server):
    """The whole point: two replicas sweeping the same tick split the list.

    The generators are advanced in lockstep so their claims genuinely overlap
    in time — running one to exhaustion first would pass even if ``claim_each``
    never locked anything at all.
    """
    replica_a = claim_each("db", ITEMS, _key_for)
    replica_b = claim_each("db", ITEMS, _key_for)

    got_a: list[str] = []
    got_b: list[str] = []
    while True:
        try:
            got_a.append(next(replica_a))
            got_b.append(next(replica_b))
        except StopIteration:
            break

    assert set(got_a).isdisjoint(got_b), "two replicas claimed the same item at once"
    assert set(got_a) | set(got_b) == set(ITEMS), "an item was claimed by neither replica"
    assert got_a and got_b, "one replica did everything — no partitioning happened"


def test_a_finished_pass_frees_its_items_for_a_slower_replica(server):
    """The documented limit of lock-based claiming, pinned deliberately.

    A claim cannot outlive the pass that took it — the connection carrying it
    closes at the end. So a replica still scanning after a faster replica's
    pass has finished *can* reach an item that replica already completed and
    redo it. That is why every sweep body has to be idempotent, and why this
    is a lock rather than a durable lease.
    """
    fast = claim_each("db", ITEMS, _key_for)
    first_claim = next(fast)
    fast.close()  # the fast replica's pass ends, releasing everything

    slow = list(claim_each("db", ITEMS, _key_for))

    assert first_claim in slow
    assert server.held == {}


def test_locks_are_released_after_exhaustion(server):
    """A finished sweep must leave nothing held, or the next tick finds every
    key taken by a sweep that already ended."""
    assert list(claim_each("db", ITEMS, _key_for))
    assert server.held == {}


def test_claims_accumulate_across_the_pass(server):
    """Claims are held, not handed back each step.

    This is the property the partitioning rests on: an item stays claimed for
    the rest of the pass after its work is done, so a replica arriving later
    skips it instead of redoing it.
    """
    seen: list[str] = []
    for item in claim_each("db", ITEMS, _key_for):
        seen.append(item)
        assert set(server.held) == {lock_key(_key_for(i)) for i in seen}


def test_break_releases_the_held_lock(server):
    """Breaking out mid-loop must not strand the key it was holding — that
    would park one item until the process restarts."""
    for _item in claim_each("db", ITEMS, _key_for):
        break

    # A generator is finalised when it is collected, so drop the last reference
    # the way a real caller's stack frame would.
    gc.collect()
    assert server.held == {}


def test_exception_in_body_releases_the_lock(server):
    """An item whose work raises must not stay locked afterwards."""
    with pytest.raises(RuntimeError):
        for _item in claim_each("db", ITEMS, _key_for):
            raise RuntimeError("work failed")

    assert server.held == {}


def test_empty_collection_opens_no_connection(server):
    """An idle sweep should not cost a connect/auth round trip."""
    assert list(claim_each("db", [], _key_for)) == []
    assert server.connections == []


def test_one_connection_for_the_whole_iteration(server):
    """``get_lock_engine`` is NullPool, so a connection per item would mean a
    TCP connect and auth handshake per item."""
    list(claim_each("db", ITEMS, _key_for))
    assert len(server.connections) == 1
    assert server.connections[0].closed
