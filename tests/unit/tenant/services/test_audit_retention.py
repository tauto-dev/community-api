"""Audit retention: old events go, recent ones stay, 0 keeps everything."""

from datetime import UTC, datetime, timedelta

import pytest

from tenant.models.AuditEvent import AuditEvent
from tenant.services import audit_retention
from tenant.services import run_reconciler as rr

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 21, tzinfo=UTC)


def _events(db, *ages_in_days):
    for i, age in enumerate(ages_in_days):
        event = AuditEvent(action="update", resource_type="plays", resource_name=f"p{i}")
        db.add(event)
        db.flush()
        event.at = NOW - timedelta(days=age)
    db.flush()


def test_events_older_than_the_retention_are_deleted(tenant_db, monkeypatch):
    monkeypatch.setattr(audit_retention, "_BATCH", 2)  # several batches
    _events(tenant_db, 400, 380, 366, 364, 1)

    assert audit_retention.prune_audit_events(tenant_db, NOW, 365) == 3
    assert sorted(e.resource_name for e in tenant_db.query(AuditEvent)) == ["p3", "p4"]


def test_zero_days_keeps_everything(tenant_db, monkeypatch):
    _events(tenant_db, 4000)
    monkeypatch.setenv("AUDIT_RETENTION_DAYS", "0")

    assert audit_retention.retention_days() == 0
    assert audit_retention.prune_audit_events(tenant_db, NOW, 0) == 0
    assert tenant_db.query(AuditEvent).count() == 1


def _one_tick(mocker, failing: set[str]):
    mocker.patch.object(rr, "_discover_tenant_namespaces", return_value=["a", "b"])
    mocker.patch.object(audit_retention, "claim_each", lambda _db, items, _key: iter(items))
    mocker.patch.object(audit_retention._stop_event, "is_set", return_value=False)
    mocker.patch.object(audit_retention._stop_event, "wait", return_value=True)

    def scope(namespace):
        if namespace in failing:
            raise RuntimeError("tenant db down")
        return mocker.MagicMock()

    mocker.patch.object(audit_retention, "background_session_scope", scope)
    mocker.patch.object(audit_retention, "prune_audit_events", return_value=0)
    return mocker.patch.object(audit_retention, "_record_sweep_completed")


def test_sweep_is_not_recorded_when_every_namespace_failed(mocker):
    recorded = _one_tick(mocker, failing={"a", "b"})

    audit_retention._sweep_loop()

    recorded.assert_not_called()


def test_sweep_is_recorded_when_some_namespaces_succeed(mocker):
    recorded = _one_tick(mocker, failing={"a"})

    audit_retention._sweep_loop()

    recorded.assert_called_once()
