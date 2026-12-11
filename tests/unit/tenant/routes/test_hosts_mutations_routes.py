"""Hosts write paths: create, update, bulk delete, delete."""

import pytest

from tenant.models.Credential import Credential
from tenant.models.Host import Host
from tenant.routes.v1 import hosts_mutations

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"


@pytest.fixture
def client(route_client, tenant_db):
    tenant_db.add_all([Credential(name="ssh-key"), Host(name="web", ip="web.example.com")])
    tenant_db.flush()
    return route_client(hosts_mutations)


def _host(tenant_db, name):
    tenant_db.expire_all()
    return tenant_db.query(Host).filter_by(name=name).first()


def test_create(client, tenant_db):
    resp = client.post(
        f"/api/v1/hosts{NS}",
        data={"name": "api", "hostname": "api.example.com", "credential": "ssh-key"},
    )

    assert resp.status_code == 201, resp.text
    assert resp.json() == {"message": "Host created", "name": "api"}
    host = _host(tenant_db, "api")
    assert host.ip == "api.example.com"
    assert host.credential.name == "ssh-key"
    assert host.createdBy == "bob"


@pytest.mark.parametrize(
    ("data", "code"),
    [
        ({"name": "api"}, 400),
        ({"name": "web", "hostname": "x.example.com"}, 409),
        ({"name": "api", "hostname": "x.example.com", "credential": "nope"}, 404),
        ({"name": "api", "hostname": "localhost"}, 400),
    ],
)
def test_create_rejects(client, data, code):
    assert client.post(f"/api/v1/hosts{NS}", data=data).status_code == code


def test_create_failure_hides_exception_text(client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("psycopg: password=s3cr3t")

    monkeypatch.setattr("tenant.services.host_service.record_version", boom)

    resp = client.post(f"/api/v1/hosts{NS}", data={"name": "api", "hostname": "a.example.com"})

    assert resp.status_code == 500
    assert "s3cr3t" not in resp.text


def test_update_renames_and_retargets(client, tenant_db):
    resp = client.post(
        f"/api/v1/hosts/web{NS}",
        data={"name": "web2", "ip": "new.example.com", "environment": "stage: prod"},
    )

    assert resp.status_code == 200, resp.text
    host = _host(tenant_db, "web2")
    assert (host.ip, host.hostname, host.environment, host.updatedBy) == (
        "new.example.com",
        "new.example.com",
        "stage: prod",
        "bob",
    )


def test_update_rejects_variables_that_are_not_a_mapping(client, tenant_db):
    resp = client.post(f"/api/v1/hosts/web{NS}", data={"environment": "- a\n- b"})

    assert resp.status_code == 422
    assert "mapping" in resp.json()["detail"]


def test_update_rejects(client, tenant_db):
    tenant_db.add(Host(name="db"))
    tenant_db.flush()

    assert client.post(f"/api/v1/hosts/missing{NS}", data={}).status_code == 404
    assert client.post(f"/api/v1/hosts/web{NS}", data={"name": "db"}).status_code == 409
    assert client.post(f"/api/v1/hosts/web{NS}", data={"port": "70000"}).status_code == 422
    assert client.post(f"/api/v1/hosts/web{NS}", data={"credential": "nope"}).status_code == 404


def test_bulk_delete(client, tenant_db):
    resp = client.request("DELETE", f"/api/v1/hosts/bulk{NS}", json={"names": ["web", "ghost"]})

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"deleted": ["web"], "errors": {"ghost": "Not found"}}
    assert _host(tenant_db, "web") is None


def test_delete(client, tenant_db):
    assert client.delete(f"/api/v1/hosts/web{NS}").json() == {"message": "Host deleted"}
    assert _host(tenant_db, "web") is None
    assert client.delete(f"/api/v1/hosts/web{NS}").status_code == 404


@pytest.mark.parametrize(
    "bad",
    [{"port": "ssh"}, {"hostname": "h" * 65}, {"description": "d" * 1025}, {"name": "n" * 65}],
)
def test_create_refuses_invalid_form(client, bad):
    data = {"name": "api", "hostname": "a.example.com", **bad}

    assert client.post(f"/api/v1/hosts{NS}", data=data).status_code == 422


def test_update_refuses_overlong_environment(client):
    resp = client.post(f"/api/v1/hosts/web{NS}", data={"environment": "e" * 4097})

    assert resp.status_code == 422
