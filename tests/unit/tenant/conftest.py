"""Fixtures shared by tenant route tests, core and cloud.

``route_client(module, roles=...)`` mounts one router on a bare FastAPI app with auth
bypassed and ``get_db_session`` pointed at the in-memory tenant DB. FastAPI
validates every response against the route's ``response_model``, so a shape
mismatch fails the test instead of reaching the frontend.
"""

from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.models.NamespaceUser import NamespaceUser
from tenant.utils.auth_context import (
    NamespaceContext,
    get_namespace_context,
    get_namespace_member_context_jwt,
    get_tenant_db,
)

NAMESPACE = "tenant-a"


@pytest.fixture
def route_client(tenant_db, monkeypatch):
    def make(module, roles=()) -> TestClient:
        app = FastAPI()
        app.include_router(module.router)
        user = cast(NamespaceUser, SimpleNamespace(name="bob", user_id=None, roles=list(roles)))
        ctx = NamespaceContext(user=user, namespace=NAMESPACE)
        app.dependency_overrides[get_namespace_context] = lambda: ctx
        app.dependency_overrides[get_namespace_member_context_jwt] = lambda: ctx
        monkeypatch.setattr(module, "get_db_session", lambda _ns: iter([tenant_db]), raising=False)
        app.dependency_overrides[get_tenant_db] = lambda: tenant_db
        return TestClient(app)

    return make
