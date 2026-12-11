"""Hosts routes return the documented response shapes."""

from datetime import date

import pytest

from tenant.models.Credential import Credential
from tenant.models.Host import Host
from tenant.models.HostFact import HostFact
from tenant.routes.v1 import hosts

pytestmark = pytest.mark.unit


@pytest.fixture
def client(route_client, tenant_db):
    cred = Credential(name="ssh-key")
    tenant_db.add_all(
        [
            cred,
            Host(name="web", ip="10.0.0.1", credential=cred),
            Host(name="db"),
            HostFact(host_name="web", os_name="Ubuntu", eol_date=date(2029, 4, 30)),
        ]
    )
    tenant_db.flush()
    return route_client(hosts)


def test_list_folds_in_latest_facts(client):
    resp = client.get("/api/v1/hosts?namespace=tenant-a&sort_by=name&order=asc")

    assert resp.status_code == 200, resp.text
    db_row, web_row = resp.json()["data"]
    assert db_row["os_name"] is None
    assert web_row["credential"] == "ssh-key"
    assert web_row["os_name"] == "Ubuntu"
    assert web_row["eol_date"] == "2029-04-30"


def test_detail(client):
    resp = client.get("/api/v1/hosts/web?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["ip"] == "10.0.0.1"
    assert data["inventories"] == []


def test_facts(client):
    resp = client.get("/api/v1/hosts/web/facts?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["eol_date"] == "2029-04-30"
    assert client.get("/api/v1/hosts/db/facts?namespace=tenant-a").status_code == 404


def test_fact_history_is_paginated_newest_first(client, tenant_db):
    from tenant.models.HostFactHistory import HostFactHistory

    tenant_db.add_all(
        [
            HostFactHistory(host_name="web", facts={"kernel": "6.1"}, run_name="r-1"),
            HostFactHistory(
                host_name="web",
                facts={"kernel": "6.8"},
                changes=[{"key": "kernel", "before": "6.1", "after": "6.8"}],
                run_name="r-2",
            ),
            HostFactHistory(host_name="db", facts={}, run_name="r-3"),
        ]
    )
    tenant_db.flush()

    resp = client.get("/api/v1/hosts/web/facts/history?namespace=tenant-a&page_size=1")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["meta"]["total_count"] == 2
    (row,) = body["data"]
    assert row["run_name"] == "r-2"
    assert row["changes"] == [{"key": "kernel", "before": "6.1", "after": "6.8"}]
    assert "facts" not in row


def test_fact_history_is_empty_for_unknown_hosts(client):
    resp = client.get("/api/v1/hosts/nobody/facts/history?namespace=tenant-a")

    assert resp.status_code == 200
    assert resp.json()["data"] == []
