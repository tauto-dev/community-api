"""Runner lookups the scheduler builds on: eligibility and load."""

import pytest

from shared.models.KubernetesCluster import TenantKubernetesCluster
from tenant.models.Run import Run
from tenant.services import runner_lookup

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tenant_db, monkeypatch):
    monkeypatch.setattr(runner_lookup, "_detached", lambda _ns, query, _default: query(tenant_db))
    return tenant_db


def _runners(db, *specs):
    rows = [TenantKubernetesCluster(name=n, host="https://h", enabled=e) for n, e in specs]
    db.add_all(rows)
    db.flush()
    return rows


def test_enabled_runners_skips_disabled_ones_oldest_first(db):
    _runners(db, ("a", True), ("b", False), ("c", True))

    assert [r.name for r in runner_lookup.enabled_runners("ns")] == ["a", "c"]


def test_active_run_counts_ignores_finished_runs(db):
    a, b = _runners(db, ("a", True), ("b", True))
    db.add_all(
        Run(name=f"r{i}", status=s, runner_id=r.id)
        for i, (r, s) in enumerate(
            [(a, "running"), (a, "pending"), (b, "running"), (b, "succeeded"), (b, "failed")]
        )
    )
    db.flush()

    assert runner_lookup.active_run_counts(db) == {a.id: 2, b.id: 1}
