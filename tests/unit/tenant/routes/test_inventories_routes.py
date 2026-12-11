"""Inventories routes return the documented response shapes."""

import pytest

from tenant.models.Host import Host
from tenant.models.Inventory import Inventory
from tenant.routes.v1 import inventories

pytestmark = pytest.mark.unit


def _seed(tenant_db, count: int, start: int = 0) -> None:
    for i in range(start, start + count):
        tenant_db.add(
            Inventory(name=f"inv-{i}", hosts=[Host(name=f"h-{i}-a"), Host(name=f"h-{i}-b")])
        )
    tenant_db.flush()


def test_list_includes_host_names(route_client, tenant_db):
    _seed(tenant_db, 1)
    resp = route_client(inventories).get("/api/v1/inventories?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    row = resp.json()["data"][0]
    assert sorted(row["hosts"]) == ["h-0-a", "h-0-b"]
    assert "environment" not in row


def test_list_query_count_is_constant(route_client, tenant_db, count_queries):
    client = route_client(inventories)

    def queries() -> int:
        tenant_db.expire_all()
        with count_queries() as statements:
            assert client.get("/api/v1/inventories?namespace=tenant-a").status_code == 200
        return len(statements)

    _seed(tenant_db, 1)
    one = queries()
    _seed(tenant_db, 4, start=1)

    # Regression: hosts were lazy-loaded once per inventory row (N+1).
    assert queries() == one


def test_detail(route_client, tenant_db):
    _seed(tenant_db, 1)
    resp = route_client(inventories).get("/api/v1/inventories/inv-0?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["environment"] == ""
    assert data["plays"] == []


def test_create_saves_groups_and_detail_returns_them(route_client, tenant_db):
    tenant_db.add_all([Host(name="web-1"), Host(name="web-2")])
    tenant_db.flush()
    client = route_client(inventories)
    groups = "web:\n  hosts: [web-1, web-2]\n  vars: {http_port: 80}\n"

    resp = client.post(
        "/api/v1/inventories?namespace=tenant-a",
        data={"name": "prod", "hosts": ["web-1", "web-2"], "groups": groups},
    )

    assert resp.status_code == 201, resp.text
    detail = client.get("/api/v1/inventories/prod?namespace=tenant-a").json()["data"]
    assert detail["groups"] == groups


def test_update_rejects_groups_naming_a_host_outside_the_inventory(route_client, tenant_db):
    _seed(tenant_db, 1)
    client = route_client(inventories)

    resp = client.post(
        "/api/v1/inventories/inv-0?namespace=tenant-a",
        data={"groups": "web: {hosts: [h-0-a, stranger]}"},
    )

    assert resp.status_code == 422
    assert "stranger" in resp.json()["detail"]


def test_delete_all_removes_every_inventory_in_a_constant_number_of_statements(
    route_client, tenant_db, count_queries
):
    client = route_client(inventories)

    def statements_for(count: int, start: int) -> int:
        _seed(tenant_db, count, start=start)
        tenant_db.flush()
        tenant_db.expire_all()
        with count_queries() as statements:
            assert client.delete("/api/v1/inventories?namespace=tenant-a").status_code == 200
        assert tenant_db.query(Inventory).count() == 0
        return len(statements)

    # Regression: every inventory was loaded, then deleted and committed one by one.
    assert statements_for(1, start=0) == statements_for(4, start=10)


@pytest.mark.parametrize(
    "data",
    [
        {"name": ""},
        {"name": "n" * 65},
        {"name": "prod", "description": "d" * 1025},
        {"name": "prod", "environment": "e" * 4097},
    ],
)
def test_create_refuses_an_invalid_form(route_client, data):
    client = route_client(inventories)

    assert client.post("/api/v1/inventories?namespace=tenant-a", data=data).status_code == 422


def test_create_refuses_malformed_known_hosts_and_stores_valid_ones(route_client, tenant_db):
    client = route_client(inventories)
    key = "AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"

    bad = client.post(
        "/api/v1/inventories?namespace=tenant-a", data={"name": "p", "known_hosts": "web only"}
    )
    good = client.post(
        "/api/v1/inventories?namespace=tenant-a",
        data={"name": "p", "known_hosts": f"\nweb ssh-ed25519 {key}\n"},
    )

    assert bad.status_code == 422
    assert good.status_code == 201, good.text
    detail = client.get("/api/v1/inventories/p?namespace=tenant-a").json()["data"]
    assert detail["known_hosts"] == f"web ssh-ed25519 {key}\n"
