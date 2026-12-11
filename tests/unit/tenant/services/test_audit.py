"""Audit log: every ORM change of an audited model leaves a row in the same flush."""

import pytest

from tenant.models.AuditEvent import AuditEvent
from tenant.models.Credential import Credential
from tenant.models.Host import Host
from tenant.models.Play import Play
from tenant.models.Run import Run
from tenant.services import audit
from tenant.utils.auth_permissions import resolve_blueprint_name

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _listener():
    audit.install()
    audit.set_actor("alice")
    yield
    audit.set_actor(None)


def _events(db):
    return [
        (e.actor, e.action, e.resource_type, e.resource_name, e.detail)
        for e in db.query(AuditEvent).order_by(AuditEvent.id)
    ]


def test_create_update_delete_are_logged_with_the_actor(tenant_db):
    host = Host(name="web-1", ip="10.0.0.1")
    tenant_db.add(host)
    tenant_db.commit()
    host.ip = "10.0.0.2"
    host.updatedBy = "alice"  # bookkeeping only: not listed
    tenant_db.commit()
    tenant_db.delete(host)
    tenant_db.commit()

    assert _events(tenant_db) == [
        ("alice", "create", "hosts", "web-1", ""),
        ("alice", "update", "hosts", "web-1", "ip"),
        ("alice", "delete", "hosts", "web-1", ""),
    ]


def test_updates_list_field_names_never_values(tenant_db):
    credential = Credential(name="ssh", password="old-ciphertext")
    tenant_db.add(credential)
    tenant_db.commit()
    credential.password = "new-ciphertext"
    tenant_db.commit()

    update = tenant_db.query(AuditEvent).filter_by(action="update").one()
    assert update.detail == "password"
    assert "ciphertext" not in "".join(str(v) for v in _events(tenant_db))


def test_a_rolled_back_change_leaves_no_audit_row(tenant_db):
    tenant_db.add(Host(name="ghost"))
    tenant_db.flush()
    tenant_db.rollback()

    assert _events(tenant_db) == []


def test_runs_log_who_started_them_but_not_their_status_churn(tenant_db):
    audit.set_actor(None)  # e.g. the schedule sweep thread
    run = Run(name="deploy-1", play=Play(name="deploy"), runnedBy="schedule:nightly")
    tenant_db.add(run)
    tenant_db.commit()
    run.status = "succeeded"
    tenant_db.commit()

    assert ("schedule:nightly", "start", "runs", "deploy-1", "") in _events(tenant_db)
    assert not [e for e in _events(tenant_db) if e[2] == "runs" and e[1] == "update"]
    assert ("system", "create", "plays", "deploy", "") in _events(tenant_db)


def test_reading_the_audit_log_needs_the_security_permission():
    assert resolve_blueprint_name("/api/v1/audit") == "security"
    assert resolve_blueprint_name("/api/v1/audit/export") == "security"
