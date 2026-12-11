from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.models.Namespace import Namespace
from shared.models.User import User
from shared.security.internal_client import _headers


@pytest.fixture(autouse=True)
def tenant_api(monkeypatch):
    """Serve root's calls to the tenant API in-process, with tenant's own route:
    namespace creation still creates and migrates a real tenant database."""
    from tenant.routes import internal

    app = FastAPI()
    app.include_router(internal.router)
    client = TestClient(app)

    def call(method, env_var, path, **_):
        response = client.request(method, path, headers=_headers(env_var))
        return response.status_code, response.json()

    monkeypatch.setattr("root.services.tenant_provisioner.internal_call", call)


@pytest.mark.integration
@pytest.mark.cloud_only  # workspace create/delete is SaaS-only
def test_namespace_lifecycle_create_list_and_delete(root_client, root_db, csrf_headers):
    suffix = uuid4().hex[:8]
    email = f"namespace-{suffix}@example.com"
    password = "strongpassword123"
    name = f"namespaceuser{suffix}"
    namespace_name = f"ns{suffix}"

    register_response = root_client.post(
        "/api/v1/auth/register",
        data={"email": email, "password": password, "name": name},
    )
    assert register_response.status_code == 201
    # Skip the emailed code: test_auth_flow covers it.
    root_db.query(User).filter_by(email=email).update({"email_verified": True})
    root_db.commit()

    login_response = root_client.post(
        "/api/v1/auth/login",
        data={"email": email, "password": password},
    )
    assert login_response.status_code == 200
    token = login_response.json()["data"]
    auth_headers = {"Authorization": f"Bearer {token}"}

    create_response = root_client.post(
        "/api/v1/namespaces",
        headers={**auth_headers, **csrf_headers},
        data={"name": namespace_name},
    )

    assert create_response.status_code == 201
    assert create_response.json() == {
        "message": "Namespace created successfully",
        "name": namespace_name,
    }

    list_response = root_client.get("/api/v1/namespaces", headers=auth_headers)

    assert list_response.status_code == 200
    assert namespace_name in list_response.json()["data"]

    delete_response = root_client.delete(
        f"/api/v1/namespaces/{namespace_name}",
        headers={**auth_headers, **csrf_headers},
    )

    # Deletion is accepted, not performed: billing has to close with a final
    # invoice and a retention window has to elapse before anything is destroyed.
    assert delete_response.status_code == 202
    assert delete_response.json()["name"] == namespace_name

    # Access is revoked immediately — the namespace leaves the caller's list…
    after_delete = root_client.get("/api/v1/namespaces", headers=auth_headers)
    assert after_delete.status_code == 200
    assert namespace_name not in after_delete.json()["data"]

    # …while the record itself survives for the reaper to close out. Destroying
    # it here would be the old behaviour: a dropped database and a live Stripe
    # subscription with nothing left to bill against.
    assert root_db.query(Namespace).filter_by(name=namespace_name).first() is not None
