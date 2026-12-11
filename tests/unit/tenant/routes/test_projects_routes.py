"""Projects routes return the documented response shapes."""

import pytest

from tenant.models.Credential import Credential
from tenant.models.Project import Project
from tenant.routes.v1 import projects

pytestmark = pytest.mark.unit


@pytest.fixture
def client(route_client, tenant_db):
    cred = Credential(name="git-key")
    tenant_db.add_all([cred, Project(name="demo", credential=cred), Project(name="bare")])
    tenant_db.flush()
    return route_client(projects)


def test_list_returns_credential_name(client):
    resp = client.get("/api/v1/projects?namespace=tenant-a&sort_by=name&order=asc")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["meta"] == {"total_count": 2, "page": 1, "page_size": 10}
    # Regression: the list used to always return credential=None.
    assert [(p["name"], p["credential"]) for p in body["data"]] == [
        ("bare", None),
        ("demo", "git-key"),
    ]
    assert "description" not in body["data"][0]


def test_detail_includes_description_and_plays(client):
    resp = client.get("/api/v1/projects/demo?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["credential"] == "git-key"
    assert data["description"] == ""
    assert data["plays"] == []


def test_detail_404(client):
    assert client.get("/api/v1/projects/nope?namespace=tenant-a").status_code == 404
