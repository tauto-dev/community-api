"""Plays routes return the documented response shapes."""

import pytest

from tenant.models.Play import Play
from tenant.models.Project import Project
from tenant.models.Run import Run
from tenant.routes.v1 import plays

pytestmark = pytest.mark.unit


@pytest.fixture
def client(route_client, tenant_db):
    play = Play(name="deploy", project=Project(name="app"), description="ship it")
    tenant_db.add_all([play, Run(name="run-1", play=play)])
    tenant_db.flush()
    return route_client(plays)


def test_list(client):
    resp = client.get("/api/v1/plays?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    row = resp.json()["data"][0]
    assert row["project"] == "app"
    assert row["inventory"] is None
    assert "description" not in row


def test_detail_omits_run_history(client):
    resp = client.get("/api/v1/plays/deploy?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["description"] == "ship it"
    # The full run-name history was loaded and sent but never used by the UI.
    assert "runs" not in data


def test_ansible_versions(client, monkeypatch):
    monkeypatch.setenv("ANSIBLE_IMAGES", "2.19=img:a,2.20=img:b")

    resp = client.get("/api/v1/plays/ansible-versions?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"data": ["2.19", "2.20"]}
