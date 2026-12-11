"""Audit routes: newest first, filters, and a spreadsheet-safe CSV export."""

import pytest

from tenant.models.AuditEvent import AuditEvent
from tenant.routes.v1 import audit as audit_routes

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"


@pytest.fixture
def client(route_client, tenant_db):
    for name, actor, action, rtype in [
        ("web-1", "alice", "create", "hosts"),
        ("deploy", "bob", "delete", "plays"),
        ("=HYPERLINK(1)", "bob", "update", "hosts"),
    ]:
        tenant_db.add(
            AuditEvent(actor=actor, action=action, resource_type=rtype, resource_name=name)
        )
        tenant_db.flush()  # distinct ids: newest-first falls back to id order
    return route_client(audit_routes)


def test_lists_newest_first_and_filters(client):
    data = client.get(f"/api/v1/audit{NS}").json()
    assert data["meta"]["total_count"] == 3
    assert [e["resource_name"] for e in data["data"]] == ["=HYPERLINK(1)", "deploy", "web-1"]

    bob_hosts = client.get(f"/api/v1/audit{NS}&actor=bob&resource_type=hosts").json()["data"]
    assert [e["action"] for e in bob_hosts] == ["update"]


def test_export_is_csv_with_formulas_neutralised(client):
    resp = client.get(f"/api/v1/audit/export{NS}")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    lines = resp.text.splitlines()
    assert lines[0] == "at,actor,action,resource_type,resource_name,detail,request_id"
    assert "'=HYPERLINK(1)" in lines[1]
