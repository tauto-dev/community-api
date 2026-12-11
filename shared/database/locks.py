"""PostgreSQL advisory locks — mutual exclusion across replicas.

``lock_key`` derives a stable bigint key from a name. Two variants are offered:

- ``try_advisory_lock`` never blocks — used by periodic background sweeps, where
  a replica that loses the race should skip its tick and retry on the next one
  rather than queue behind the winner and immediately re-run work just done.
- ``advisory_lock`` blocks up to a short timeout and then reports failure — used
  in request paths that need serialisation but must never wait indefinitely.
- ``claim_each`` takes one lock *per item* over a collection, so N replicas
  sweeping the same list work disjoint subsets of it. Prefer it over a single
  sweep-wide ``try_advisory_lock`` whenever the per-item work is the expensive
  part: one global key means the winner does 100% of the work while the other
  N-1 replicas idle, so throughput never improves with replica count, and a
  winner that dies mid-sweep costs the entire tick instead of one item.

Both take their connection from ``DatabaseManager.get_lock_engine`` rather than
the request engine, for two reasons:

1. **Deadlock avoidance (today).** A request that holds a session connection and
   then needs a lock connection can exhaust the request pool: every connection
   ends up held by a request waiting on a lock connection that can never be
   freed. The lock engine is ``NullPool``, so it never contends with requests.
2. **Pooler bypass (later).** Session-level advisory locks require a real
   backend session. If a transaction-mode connection pooler is ever put in front
   of PostgreSQL, this engine is the seam that points straight at the database
   while request traffic keeps going through the pooler.

The blocking-and-*raising* variant used by startup migrations lives in
``shared.database.migrations.runtime`` — migrations must fail closed, a request
must not.
"""

from __future__ import annotations

import hashlib
import random
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager

from sqlalchemy import text

from shared.database.engine import DatabaseManager


def lock_key(name: str) -> int:
    """Derive a stable 63-bit advisory-lock key from *name* (fits PG bigint)."""
    digest = hashlib.sha256(name.encode()).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFFFFFFFFFFFFFF


@contextmanager
def try_advisory_lock(database: str, key: int):
    """Yield True when this process won the session-level advisory lock, else False.

    Never blocks. The lock is held for the duration of the block on a dedicated
    AUTOCOMMIT connection, so it is released when the block exits *and* if the
    process dies mid-hold — a crashed holder cannot wedge the lock permanently.
    """
    engine = DatabaseManager.get_lock_engine(database)
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    acquired = False
    try:
        acquired = bool(conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar())
        yield acquired
    finally:
        if acquired:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            except Exception:
                pass
        conn.close()


def claim_each[T](
    database: str,
    items: Iterable[T],
    key_for: Callable[[T], str],
) -> Iterator[T]:
    """Yield each item whose per-item advisory lock this replica won.

    N replicas iterating the same collection partition it between them, instead
    of one replica doing everything behind a single sweep-wide key::

        for account in claim_each(BILLING_DB, accounts, lambda a: f"sweep:{a.name}"):
            ...  # nobody else is working this account

    **Every claim is held until the iteration ends**, not released as the loop
    advances. That is what makes this a partition rather than a queue. Released
    per item, a replica that reached an item after another had finished and let
    go of it would simply redo the work — mutual exclusion in time, but every
    replica still walking the whole list, which is worse than the single lock it
    replaces. Holding the claim means a finished item stays claimed for the rest
    of the pass and other replicas skip past it for good.

    Items are shuffled. Without that, every replica walks the list in the same
    order, so they all contend on the same first item and only pull apart by
    however long each item happens to take.

    One AUTOCOMMIT connection is reused for the whole iteration rather than one
    per item, since ``get_lock_engine`` is ``NullPool``: a connection per item
    would mean a fresh TCP connect and auth handshake per item. It also means
    closing the connection releases every claim at once — including when the
    process dies mid-pass, so a crashed replica strands nothing.

    A skipped item is never an error: another replica has it, and this replica
    moves on.

    This is a lock, not a durable lease, so it bounds one pass and no more: a
    replica still scanning after a faster replica's pass has *ended* can reach
    an item that replica already completed and redo it. Every caller's body
    must therefore be idempotent — a conditional ``UPDATE ... WHERE <expected
    state>``, a unique constraint, or an equivalent — which is the same bar
    this codebase sets for any background work. What this rules out is two
    replicas working one item *concurrently*, and a whole pass being redone.

    ponytail: holding one lock per claimed item bounds a pass by PostgreSQL's
    shared lock table (``max_locks_per_transaction`` x ``max_connections``),
    which is comfortable into the low thousands of items. Past that, move to
    the durable claim/lease in ``billing/repositories/stripe_snapshots.py``,
    which leases rows in bounded batches instead of holding the whole set.
    """
    pool = list(items)
    if not pool:
        return
    random.shuffle(pool)

    engine = DatabaseManager.get_lock_engine(database)
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    claimed: list[int] = []
    try:
        for item in pool:
            key = lock_key(key_for(item))
            if not conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar():
                continue
            claimed.append(key)
            yield item
    finally:
        # Runs on normal exhaustion, on an exception out of the caller's body,
        # and on GeneratorExit when the caller breaks — so no path leaves a
        # claim behind. Closing the connection would release them anyway; doing
        # it explicitly keeps the release observable and testable.
        for key in claimed:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            except Exception:
                pass
        conn.close()


@contextmanager
def advisory_lock(database: str, key: int, timeout: float = 5.0):
    """Yield True once the session-level advisory lock is held, else False.

    Polls once a second for at most *timeout* seconds. On timeout it yields
    False instead of raising, so a request handler decides what to return to the
    client (typically 409/503) rather than surfacing a 500. The default is short
    because this variant runs in user request paths and must never wait
    indefinitely.

    The lock is held on a dedicated AUTOCOMMIT connection for the duration of
    the block and is released when the block exits *and* if the process dies
    mid-hold.
    """
    engine = DatabaseManager.get_lock_engine(database)
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    deadline = time.monotonic() + timeout
    acquired = False
    try:
        while True:
            acquired = bool(
                conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}).scalar()
            )
            if acquired:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(1.0, remaining))
        yield acquired
    finally:
        if acquired:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            except Exception:
                pass
        conn.close()
