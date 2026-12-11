"""Runner selection: pinning, least-busy choice, per-runner caps, claims."""

import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from tenant.services import run_claims
from tenant.services import runner_scheduling as sched
from tenant.services.run_claims import RUNNER_CLAIMS
from tenant.services.runner_types import RunTarget

pytestmark = pytest.mark.unit


class FakeZsetRedis:
    """The sorted-set subset the scheduler uses, pipelined or not."""

    def __init__(self):
        self.sets: dict[str, dict[str, float]] = {}
        self._queued: list = []

    def pipeline(self):
        self._queued = []
        return self

    def execute(self):
        results, self._queued = [f() for f in self._queued], []
        return results

    def _q(self, fn):
        self._queued.append(fn)
        return self

    def zadd(self, key, mapping):
        return self._q(lambda: self.sets.setdefault(key, {}).update(mapping))

    def zremrangebyscore(self, key, _min, max_):
        def run():
            zset = self.sets.get(key, {})
            for member in [m for m, score in zset.items() if score <= max_]:
                del zset[member]

        return self._q(run)

    def zcard(self, key):
        return self._q(lambda: len(self.sets.get(key, {})))

    def expire(self, key, _ttl):
        return self._q(lambda: True)

    def zrem(self, key, member):
        return self.sets.get(key, {}).pop(member, None)


def _runner(id, name, enabled=True, cap=None):
    return SimpleNamespace(id=id, name=name, enabled=enabled, max_concurrent_runs=cap)


@pytest.fixture
def redis(monkeypatch):
    fake = FakeZsetRedis()
    monkeypatch.setattr(run_claims, "get_redis", lambda: fake)
    return fake


@pytest.fixture
def lock(monkeypatch):
    state = {"held": True}

    @contextmanager
    def fake_lock(_db, _key, _timeout):
        yield state["held"]

    monkeypatch.setattr(sched, "advisory_lock", fake_lock)
    return state


@pytest.fixture
def db_load(monkeypatch):
    load: dict[int, int] = {}
    monkeypatch.setattr(sched, "active_runs_by_runner", lambda _ns: load)
    return load


# ── schedule_target: which runners are eligible ─────────────────


@pytest.mark.cloud_only
def test_customer_without_any_runner_fails(mocker):
    mocker.patch.object(sched, "enabled_runners", return_value=[])

    with pytest.raises(ValueError, match="No enabled external runner"):
        sched.schedule_target("ns", "customer")


def test_auto_without_any_runner_uses_app_infra(mocker):
    mocker.patch.object(sched, "enabled_runners", return_value=[])

    assert sched.schedule_target("ns", "auto") == RunTarget("tauto")


@pytest.mark.cloud_only
def test_auto_reserves_among_enabled_runners(mocker):
    eu = _runner(2, "eu")
    mocker.patch.object(sched, "enabled_runners", return_value=[eu])
    reserve = mocker.patch.object(sched, "reserve_runner", return_value=eu)

    assert sched.schedule_target("ns", "auto", 9, "job-1") == RunTarget("customer", 2, "eu")
    reserve.assert_called_once_with("ns", "job-1", [eu])


@pytest.mark.cloud_only
def test_customer_pinned_runner_is_the_only_candidate(mocker):
    us = _runner(5, "us")
    mocker.patch.object(sched, "get_runner", return_value=us)
    listed = mocker.patch.object(sched, "enabled_runners")
    reserve = mocker.patch.object(sched, "reserve_runner", return_value=us)

    assert sched.schedule_target("ns", "customer", 5, "job-1") == RunTarget("customer", 5, "us")
    reserve.assert_called_once_with("ns", "job-1", [us])
    listed.assert_not_called()


@pytest.mark.cloud_only
def test_customer_pinned_disabled_runner_fails(mocker):
    mocker.patch.object(sched, "get_runner", return_value=_runner(5, "us", enabled=False))

    with pytest.raises(ValueError, match="Runner 'us' is disabled"):
        sched.schedule_target("ns", "customer", 5)


def test_tauto_ignores_runners(mocker):
    listed = mocker.patch.object(sched, "enabled_runners")

    assert sched.schedule_target("ns", "tauto", 5) == RunTarget("tauto")
    listed.assert_not_called()


# ── reserve_runner: load, caps, claims ──────────────────────────


def test_picks_least_loaded_counting_db_runs_and_claims(redis, lock, db_load):
    a, b = _runner(1, "a"), _runner(2, "b")
    db_load[2] = 1
    RUNNER_CLAIMS.add("ns", 1, "in-flight-1")
    RUNNER_CLAIMS.add("ns", 1, "in-flight-2")

    assert sched.reserve_runner("ns", "job", [a, b]).name == "b"
    assert "job" in redis.sets[RUNNER_CLAIMS.key("ns", 2)]


def test_tie_goes_to_the_oldest(redis, lock, db_load):
    assert sched.reserve_runner("ns", "job", [_runner(1, "a"), _runner(2, "b")]).name == "a"


def test_a_full_runner_is_skipped(redis, lock, db_load):
    db_load[1] = 2

    chosen = sched.reserve_runner("ns", "job", [_runner(1, "a", cap=2), _runner(2, "b", cap=5)])

    assert chosen.name == "b"


def test_in_flight_claims_count_against_the_cap(redis, lock, db_load):
    """Two submissions racing for the last slot: the second sees the first's claim."""
    only = _runner(1, "a", cap=1)
    sched.reserve_runner("ns", "job-1", [only])

    with pytest.raises(HTTPException) as exc:
        sched.reserve_runner("ns", "job-2", [only])

    assert exc.value.status_code == 503


def test_released_and_expired_claims_free_the_slot(redis, lock, db_load):
    only = _runner(1, "a", cap=1)
    sched.reserve_runner("ns", "job-1", [only])
    RUNNER_CLAIMS.release("ns", 1, "job-1")
    assert sched.reserve_runner("ns", "job-2", [only]).name == "a"

    redis.sets[RUNNER_CLAIMS.key("ns", 1)]["job-2"] = time.time() - 1  # expired
    assert sched.reserve_runner("ns", "job-3", [only]).name == "a"


def test_contended_lock_is_a_retryable_503(redis, lock, db_load):
    lock["held"] = False

    with pytest.raises(HTTPException) as exc:
        sched.reserve_runner("ns", "job", [_runner(1, "a")])

    assert exc.value.status_code == 503


def test_run_releases_its_claim_whatever_happens(redis):
    class Runner:
        _runner_claim = None

        @run_claims.releases_run_claims
        def run(self, play, key, job_name, namespace):
            self._runner_claim = 1
            self._network_claim = 7
            raise RuntimeError("boom")

    RUNNER_CLAIMS.add("ns", 1, "job")
    run_claims.NETWORK_CLAIMS.add("ns", 7, "job")
    runner = Runner()
    with pytest.raises(RuntimeError):
        runner.run(None, "k", "job", "ns")

    assert redis.sets[RUNNER_CLAIMS.key("ns", 1)] == {}
    assert redis.sets[run_claims.NETWORK_CLAIMS.key("ns", 7)] == {}
    assert (runner._runner_claim, runner._network_claim) == (None, None)


def test_unreadable_load_is_a_retryable_503(redis, lock, monkeypatch):
    from sqlalchemy.exc import OperationalError

    def down(_ns):
        raise OperationalError("SELECT", {}, Exception("db down"))

    monkeypatch.setattr(sched, "active_runs_by_runner", down)

    with pytest.raises(HTTPException) as exc:
        sched.reserve_runner("ns", "job", [_runner(1, "a")])

    assert exc.value.status_code == 503
    assert redis.sets == {}  # nothing claimed
