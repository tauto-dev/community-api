"""Inventory source CRUD and the synced hosts view."""

import json

import pytest

from tenant.models.Credential import Credential, CredentialType
from tenant.models.Inventory import Inventory
from tenant.routes.v1 import inventory_sources

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"
URL = f"/api/v1/inventories/cloud/source{NS}"


@pytest.fixture
def client(route_client, tenant_db):
    tenant_db.add_all(
        [
            Inventory(name="cloud"),
            Credential(name="aws", type=CredentialType.AWS),
            Credential(name="ssh", type=CredentialType.SERVER),
        ]
    )
    tenant_db.flush()
    return route_client(inventory_sources)


def _body(**kw):
    return {"plugin": "aws_ec2", "credential": "aws", "host_credential": "ssh"} | kw


def test_create_then_read_source(client):
    resp = client.post(URL, json=_body(config="regions: [eu-west-3]\n", cron="0 * * * *"))
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert (data["credential"], data["host_credential"]) == ("aws", "ssh")
    assert data["next_sync_at"] is not None

    assert client.get(URL).json()["data"]["config"] == "regions: [eu-west-3]\n"


@pytest.mark.parametrize(
    "body",
    [
        _body(credential="ssh"),  # not an aws credential
        _body(host_credential="aws"),  # not an SSH credential
        _body(credential="missing"),
        _body(config="- not a mapping"),
        _body(cron="every hour"),
        _body(plugin="gcp_compute"),  # aws credential for a gcp plugin
    ],
)
def test_invalid_source_is_refused(client, body):
    assert client.post(URL, json=body).status_code == 422


def test_unknown_inventory_and_missing_source_are_404(client):
    assert client.post(f"/api/v1/inventories/nope/source{NS}", json=_body()).status_code == 404
    assert client.get(URL).status_code == 404


def test_synced_hosts_are_paged(client, tenant_db):
    client.post(URL, json=_body())
    inventory = tenant_db.query(Inventory).filter_by(name="cloud").one()
    inventory.source.snapshot = json.dumps(
        {
            "_meta": {"hostvars": {"b": {"x": 1}, "a": {}}},
            "web": {"hosts": ["a"]},
        }
    )
    tenant_db.flush()

    resp = client.get(f"/api/v1/inventories/cloud/source/hosts{NS}&page_size=1")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["data"] == [{"name": "a", "groups": ["web"], "vars": {}}]
    assert body["meta"]["total_count"] == 2


def test_delete_source(client):
    client.post(URL, json=_body())
    assert client.delete(URL).status_code == 200
    assert client.get(URL).status_code == 404


def test_sync_now_starts_a_sync_run(client, monkeypatch):
    from tenant.services.runner_types import JobResult

    client.post(URL, json=_body())
    calls = []
    monkeypatch.setattr(
        inventory_sources,
        "start_sync",
        lambda ns, sid, user: calls.append((sid, user)) or JobResult("ok", 201, run_name="job-1"),
    )
    monkeypatch.setattr(inventory_sources, "run_launch_limit", lambda: None, raising=False)

    resp = client.post(f"/api/v1/inventories/cloud/source/sync{NS}")
    assert resp.status_code == 202, resp.text
    assert resp.json()["run_name"] == "job-1"
    assert calls and calls[0][1] == "bob"


@pytest.mark.cloud_only
@pytest.mark.parametrize("network_type", ["wireguard", "openvpn", "tailscale"])
def test_a_source_can_sync_through_any_network_type(client, tenant_db, network_type):
    from tenant.models.ConnectedNetwork import ConnectedNetwork

    tenant_db.add(ConnectedNetwork(name="dc-vpn", type=network_type))
    tenant_db.flush()

    resp = client.post(URL, json=_body(connected_network="dc-vpn"))

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["connected_network"] == "dc-vpn"


@pytest.mark.cloud_only
def test_an_unknown_network_is_a_404(client):
    assert client.post(URL, json=_body(connected_network="nope")).status_code == 404
