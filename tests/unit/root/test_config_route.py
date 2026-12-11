import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.routes.v1.config import router as config_router
from shared.security.auth import configure_auth

pytestmark = pytest.mark.unit

SECRET = "test-internal-secret"


@pytest.fixture
def client(root_db):
    configure_auth("test-secret-key", SECRET)
    app = FastAPI()
    app.include_router(config_router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    with TestClient(app) as c:
        yield c


def test_config_rejects_unauthenticated(client):
    assert client.get("/api/v1/config").status_code == 401


def test_config_rejects_wrong_secret(client):
    resp = client.get("/api/v1/config", headers={"X-Internal-Secret": "nope"})
    assert resp.status_code == 401


def test_config_allows_internal_secret(client):
    resp = client.get("/api/v1/config", headers={"X-Internal-Secret": SECRET})
    assert resp.status_code == 200
    body = resp.json()
    assert "jwt_expiration_minutes" in body
    assert "validation" in body


def _edition(client):
    body = client.get("/api/v1/config", headers={"X-Internal-Secret": SECRET}).json()
    return body["edition"], body["registration_open"]


def test_config_reports_edition(client, monkeypatch, root_db, sample_user):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    assert _edition(client) == ("cloud", True)  # SaaS sign-up is open
    monkeypatch.setenv("TAUTO_EDITION", "community")
    monkeypatch.setenv("FRONTEND_URL", "https://tauto.test")
    assert _edition(client) == ("community", False)  # sample_user exists
    root_db.delete(sample_user)
    root_db.commit()
    assert _edition(client) == ("community", True)
