"""Community: plays cannot be saved with run_on=customer."""

import pytest

from shared.models.KubernetesCluster import TenantKubernetesCluster
from tenant.models.Play import Play
from tenant.routes.v1 import plays_mutations

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"


@pytest.fixture
def client(route_client, tenant_db):
    tenant_db.add(Play(name="deploy"))
    tenant_db.flush()
    return route_client(plays_mutations)


@pytest.mark.parametrize("path", ["/api/v1/plays", "/api/v1/plays/deploy"])
def test_customer_rejected_in_community(community, client, tenant_db, path):
    tenant_db.add(TenantKubernetesCluster(name="eu", host="https://h"))
    tenant_db.flush()

    resp = client.post(f"{path}{NS}", data={"name": "p", "run_on": "customer", "runner": "eu"})

    assert resp.status_code == 422
    assert resp.json()["detail"] == "external_runners_unavailable"


def test_tauto_and_auto_accepted_in_community(community, client):
    for run_on in ("tauto", "auto"):
        resp = client.post(f"/api/v1/plays/deploy{NS}", data={"run_on": run_on})
        assert resp.status_code == 200, resp.text
