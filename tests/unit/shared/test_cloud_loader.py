import importlib.util

import pytest
from fastapi.testclient import TestClient

from shared.cloud_loader import load_cloud

# The optional SaaS packages, named but never imported here.
ROOT_CLOUD = "root.cloud"
TENANT_CLOUD = "tenant.cloud"


def test_missing_package_returns_none_in_community(community, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert load_cloud(ROOT_CLOUD) is None


def test_missing_package_raises_in_cloud(monkeypatch):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(RuntimeError, match="tenant.cloud"):
        load_cloud(TENANT_CLOUD)


def test_root_app_boots_in_community_without_cloud_package(community, monkeypatch, root_db):
    import root.app as root_app
    from root.dependencies import get_root_db
    from shared.security.auth import configure_auth

    configure_auth("test-secret-key", "s3")

    monkeypatch.setattr(root_app, "cloud", None)
    app = root_app.create_app()
    app.dependency_overrides[get_root_db] = lambda: root_db
    resp = TestClient(app).get("/api/v1/config", headers={"X-Internal-Secret": "s3"})
    assert resp.status_code == 200
