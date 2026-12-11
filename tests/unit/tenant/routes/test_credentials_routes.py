"""Credentials routes never expose secret material."""

import pytest

from tenant.models.Credential import Credential
from tenant.routes.v1 import credentials
from tenant.schemas.credentials import MASKED_VALUE

pytestmark = pytest.mark.unit

SECRET = "s3cr3t-value"


@pytest.fixture
def client(route_client, tenant_db):
    tenant_db.add_all(
        [
            Credential(name="a-ssh", username="deploy", password=SECRET, key=SECRET),
            Credential(name="b-git", token="zzz-token"),
        ]
    )
    tenant_db.flush()
    return route_client(credentials)


def test_list_has_no_secret_fields(client):
    resp = client.get("/api/v1/credentials?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    assert SECRET not in resp.text
    row = next(r for r in resp.json()["data"] if r["name"] == "a-ssh")
    assert row["username"] == "deploy"
    assert row["type"] == "server"
    assert not {"password", "root_password", "key", "token"} & row.keys()


def test_detail_masks_set_secrets(client):
    resp = client.get("/api/v1/credentials/a-ssh?namespace=tenant-a")

    assert resp.status_code == 200, resp.text
    assert SECRET not in resp.text
    data = resp.json()["data"]
    assert data["password"] == MASKED_VALUE
    assert data["key"] == MASKED_VALUE
    assert data["root_password"] == ""
    assert data["token"] == ""


def test_cannot_sort_by_secret_column(client):
    """Sorting by a secret would leak its ordering; it must fall back to the default."""
    by_password = client.get("/api/v1/credentials?namespace=tenant-a&sort_by=password&order=asc")
    default = client.get("/api/v1/credentials?namespace=tenant-a")

    assert by_password.status_code == 200, by_password.text
    assert by_password.json()["data"] == default.json()["data"]
