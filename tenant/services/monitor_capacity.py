"""Bound retained work, including reservations made before job creation."""

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event, RLock
from uuid import uuid4

from shared.sweeps import jittered_interval
from tenant.services.run_monitor_heartbeat import (
    HEARTBEAT_TTL_SECONDS,
    claim_run_monitor,
    clear_run_monitor,
    touch_run_monitor,
)


class Reservation:
    def __init__(self, pool, key: tuple[str, str], owner: bytes | None):
        self.pool = pool
        self.key = key
        self.owner = owner
        self.submitted = False
        self.released = False
        self.lost = False
        self.future: Future | None = None
        self._lock = RLock()

    def active(self) -> bool:
        with self._lock:
            if self.released or self.lost or self.pool.stopping.is_set():
                return False
            if self.owner and not touch_run_monitor(*self.key, self.owner):
                self.lost = True
                return False
            return True

    def release(self) -> None:
        with self._lock:
            if self.released:
                return
            self.released = True
            if self.owner:
                clear_run_monitor(*self.key, self.owner)
        with self.pool._lock:
            if self.pool._reservations.get(self.key) is self:
                del self.pool._reservations[self.key]
                self.pool._changed.set()

    def submit(self, fn, *args, release_on_failure: bool = True) -> Future:
        with self._lock:
            if self.submitted or not self.active():
                raise RuntimeError("Work reservation is no longer available")
            self.submitted = True
            try:
                self.future = self.pool.executor.submit(self._run, fn, args)
                self.future.add_done_callback(lambda _: self.release())
                return self.future
            except BaseException:
                self.submitted = False
                if release_on_failure:
                    self.release()
                raise

    def _run(self, fn, args):
        try:
            if self.active():
                return fn(*args)
        finally:
            self.release()


class BoundedWorkPool:
    """No waiting backlog: reserved + running work cannot exceed worker count."""

    def __init__(self, workers: int, name: str, *, leases: bool = False):
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=name)
        self.capacity = workers
        self.leases = leases
        self.stopping = Event()
        self._changed = Event()
        self._lock = RLock()
        self._reservations: dict[tuple[str, str], Reservation] = {}
        self._heartbeat_executor: ThreadPoolExecutor | None = None

    def reserve(self, namespace: str, job_name: str) -> Reservation | None:
        key = (namespace, job_name)
        with self._lock:
            if (
                self.stopping.is_set()
                or key in self._reservations
                or len(self._reservations) >= self.capacity
            ):
                return None
            owner = uuid4().hex.encode() if self.leases else None
            if owner and not claim_run_monitor(namespace, job_name, owner):
                return None
            reservation = Reservation(self, key, owner)
            self._reservations[key] = reservation
            try:
                if self.leases and self._heartbeat_executor is None:
                    self._heartbeat_executor = ThreadPoolExecutor(
                        max_workers=1, thread_name_prefix="tauto-monitor-heartbeat"
                    )
                    self._heartbeat_executor.submit(self._heartbeat_loop)
            except BaseException:
                reservation.release()
                if self._heartbeat_executor:
                    self._heartbeat_executor.shutdown(wait=False, cancel_futures=True)
                    self._heartbeat_executor = None
                raise
            return reservation

    def renew(self) -> None:
        with self._lock:
            reservations = list(self._reservations.values())
        for reservation in reservations:
            reservation.active()

    def _heartbeat_loop(self) -> None:
        while not self.stopping.is_set():
            # Jittered so a fleet-wide rollout doesn't leave every replica's
            # heartbeat thread ticking in lockstep (every loop interval
            # is jittered). .set() still wakes this immediately on a
            # real change regardless of the timeout value.
            self._changed.wait(jittered_interval(HEARTBEAT_TTL_SECONDS / 3))
            self._changed.clear()
            with self._lock:
                if not self._reservations:
                    executor = self._heartbeat_executor
                    self._heartbeat_executor = None
                    if executor:
                        executor.shutdown(wait=False)
                    return
            self.renew()

    def shutdown(self, *, wait: bool = True) -> None:
        with self._lock:
            self.stopping.set()
            self._changed.set()
            reservations = list(self._reservations.values())
            heartbeat_executor = self._heartbeat_executor
        for reservation in reservations:
            if reservation.future:
                reservation.future.cancel()
            reservation.release()
        self.executor.shutdown(wait=wait, cancel_futures=True)
        if heartbeat_executor:
            heartbeat_executor.shutdown(wait=wait, cancel_futures=True)
