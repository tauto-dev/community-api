"""Tenant isolation at the authentication boundary.

A member of namespace A must never read or change namespace B. These tests run the
REAL ``get_namespace_context`` (the route tests override it, which is why this gap
existed). Only infrastructure is faked: ``DatabaseManager.create_session`` hands
out the in-memory root/tenant databases and records every database name it is
asked for, ``DatabaseManager.database_exists`` always says yes, and Redis is the
dict-backed mock. Membership, role and token decisions are the production code.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from shared.cloud_loader import load_cloud

# Not shared.database.config: a run that also collects tests/integration rebinds
# this one (see its conftest), and the auth code reads the rebound value.
from shared.database import ROOT_DB_NAME, DatabaseManager
from shared.models.APIToken import APIToken
from shared.models.Namespace import Namespace
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User
from shared.security.auth import configure_auth
from shared.security.jwt import create_jwt_token
from shared.security.tokens import hash_token
from tenant.routes.v1.routers import V1_ROUTERS
from tenant.utils.auth_context import NamespaceContext, get_namespace_context

pytestmark = pytest.mark.unit

NS_A = "teama"
NS_B = "teamb"
API_TOKEN = "tauto_" + "a" * 40


@pytest.fixture
def world(root_db, tenant_db, root_engine, tenant_engine, mock_redis, secret_key, monkeypatch):
    """alice is a member of NS_A only; NS_B exists and has other members."""
    configure_auth(secret_key, "test-internal-secret")

    alice = User(name="alice", email="alice@example.com", email_verified=True, token_version=0)
    ns_a = Namespace(name=NS_A, createdBy="alice")
    ns_b = Namespace(name=NS_B, createdBy="bob")
    alice.namespaces.append(ns_a)
    root_db.add_all([alice, ns_a, ns_b])
    root_db.commit()

    role = Role(name="reader", endpoints={"projects": "rwd"})
    tenant_db.add(NamespaceUser(name="alice", user_id=alice.id, roles=[role]))
    tenant_db.commit()

    opened: list[str] = []

    def create_session(database: str):
        opened.append(database)
        # A fresh session per call, as in production (the auth code closes it).
        return sessionmaker(bind=root_engine if database == ROOT_DB_NAME else tenant_engine)()

    def database_exists(database: str) -> bool:
        opened.append(database)
        return True

    monkeypatch.setattr(DatabaseManager, "create_session", create_session)
    monkeypatch.setattr(DatabaseManager, "database_exists", database_exists)

    token, _ = create_jwt_token(alice.id, secret_key, 0)
    root_db.add(
        APIToken(
            user_id=alice.id,
            namespace_id=ns_a.id,
            name="ci",
            token_hash=hash_token(API_TOKEN),
            permissions={"projects": ["read"]},
        )
    )
    root_db.commit()
    opened.clear()

    with patch("redis.Redis", lambda *a, **k: mock_redis):
        yield SimpleNamespace(
            user=alice, jwt=token, opened=opened, root_db=root_db, tenant_db=tenant_db
        )


def _client() -> TestClient:
    app = FastAPI()

    @app.get("/api/v1/projects")
    def projects(ctx: NamespaceContext = Depends(get_namespace_context)):
        return {"namespace": ctx.namespace, "user": ctx.user.name}

    return TestClient(app)


def _jwt(world) -> dict:
    return {"Authorization": f"Bearer {world.jwt}"}


def _tenant_dbs(world) -> list[str]:
    return [name for name in world.opened if name != ROOT_DB_NAME]


def test_member_of_a_is_accepted_in_a(world):
    resp = _client().get("/api/v1/projects", params={"namespace": NS_A}, headers=_jwt(world))

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"namespace": NS_A, "user": "alice"}
    assert set(_tenant_dbs(world)) == {NS_A}


def test_member_of_a_is_refused_in_b_and_b_database_is_never_opened(world):
    resp = _client().get("/api/v1/projects", params={"namespace": NS_B}, headers=_jwt(world))

    # 404, not 403: a non-member must not learn that the namespace exists.
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Namespace not found or access denied"
    assert _tenant_dbs(world) == []


def test_refusal_for_existing_and_nonexistent_namespace_is_identical(world):
    existing = _client().get("/api/v1/projects", params={"namespace": NS_B}, headers=_jwt(world))
    missing = _client().get(
        "/api/v1/projects", params={"namespace": "nosuchns"}, headers=_jwt(world)
    )

    assert (existing.status_code, existing.json()) == (missing.status_code, missing.json())


def test_api_token_bound_to_a_is_accepted_in_a(world):
    resp = _client().get(
        "/api/v1/projects", headers={"X-API-Token": API_TOKEN, "X-Namespace": NS_A}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["namespace"] == NS_A


def test_api_token_bound_to_a_is_refused_in_b_and_b_database_is_never_opened(world):
    resp = _client().get(
        "/api/v1/projects", headers={"X-API-Token": API_TOKEN, "X-Namespace": NS_B}
    )

    assert resp.status_code == 403
    assert resp.json()["detail"] == "API token not authorized for this namespace"
    assert _tenant_dbs(world) == []


def test_api_token_as_bearer_is_also_bound_to_its_namespace(world):
    resp = _client().get(
        "/api/v1/projects",
        headers={"Authorization": f"Bearer {API_TOKEN}", "X-Namespace": NS_B},
    )

    assert resp.status_code == 403
    assert _tenant_dbs(world) == []


@pytest.mark.parametrize(
    "bad_name",
    ["a?host=x", "UPPER", "postgres", "../teamb", "teama,teamb", "teama%00", "a" * 64, "teama;--"],
)
def test_invalid_namespace_name_is_refused_before_any_tenant_database_is_opened(world, bad_name):
    resp = _client().get("/api/v1/projects", params={"namespace": bad_name}, headers=_jwt(world))

    assert resp.status_code == 404
    assert _tenant_dbs(world) == []


def test_invalid_namespace_name_in_api_token_header_is_refused_before_any_database(world):
    resp = _client().get(
        "/api/v1/projects", headers={"X-API-Token": API_TOKEN, "X-Namespace": "a?host=x"}
    )

    assert resp.status_code == 403
    assert _tenant_dbs(world) == []


def test_missing_namespace_is_refused_before_any_tenant_database_is_opened(world):
    resp = _client().get("/api/v1/projects", headers=_jwt(world))

    assert resp.status_code == 400
    assert _tenant_dbs(world) == []


def test_jwt_user_removed_from_namespace_root_membership_is_refused(world):
    world.user.namespaces.clear()
    world.root_db.commit()

    resp = _client().get("/api/v1/projects", params={"namespace": NS_A}, headers=_jwt(world))

    assert resp.status_code == 404
    assert _tenant_dbs(world) == []


def test_jwt_user_removed_from_tenant_members_after_token_was_issued_is_refused(world):
    world.tenant_db.query(NamespaceUser).delete()
    world.tenant_db.commit()

    resp = _client().get("/api/v1/projects", params={"namespace": NS_A}, headers=_jwt(world))

    assert resp.status_code == 403


def test_jwt_user_deactivated_in_namespace_after_token_was_issued_is_refused(world):
    world.tenant_db.query(NamespaceUser).update({"is_active": False})
    world.tenant_db.commit()

    resp = _client().get("/api/v1/projects", params={"namespace": NS_A}, headers=_jwt(world))

    assert resp.status_code == 403


def test_api_token_user_removed_from_namespace_after_issue_is_refused(world):
    world.user.namespaces.clear()
    world.root_db.commit()

    resp = _client().get(
        "/api/v1/projects", headers={"X-API-Token": API_TOKEN, "X-Namespace": NS_A}
    )

    assert resp.status_code == 404
    assert _tenant_dbs(world) == []


def test_api_token_user_removed_from_tenant_members_is_refused(world):
    world.tenant_db.query(NamespaceUser).delete()
    world.tenant_db.commit()

    resp = _client().get(
        "/api/v1/projects", headers={"X-API-Token": API_TOKEN, "X-Namespace": NS_A}
    )

    assert resp.status_code == 403


def test_token_of_password_changed_user_is_refused(world):
    world.user.token_version = 1
    world.root_db.commit()

    resp = _client().get("/api/v1/projects", params={"namespace": NS_A}, headers=_jwt(world))

    assert resp.status_code == 401
    assert _tenant_dbs(world) == []


# ── Every namespace-taking GET route, with the real auth dependency ──
#
# Skipped on purpose (they authenticate differently, by design):
#   /scim/v2/...          own per-connection SCIM bearer token, not a user session
#   /api/v1/sso/auth/...  pre-auth SSO start/providers/callback routes (no session yet)
#   /internal/...         shared-secret service-to-service routes
#   /mcp                  MCP server mounted separately with its own token verifier
#   /hooks/v1/...         inbound webhooks (signed) and the provisioning callback (keyed)
# The second sweep below covers every other method and every route with path
# parameters, which are filled with placeholder values.

TENANT_CLOUD = "tenant.cloud"  # named only: the package is absent from a community export
cloud = load_cloud(TENANT_CLOUD)
_PUBLIC_PREFIXES = ("/scim/v2", "/api/v1/sso/auth", "/internal", "/mcp", "/hooks/v1")


def _isolation_app() -> FastAPI:
    # No built-in /docs, /redoc, /openapi.json: they are not tenant routes.
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    for router in (*V1_ROUTERS, *(cloud.ROUTERS if cloud else ())):
        app.include_router(router)
    return app


def _isolation_routes():
    """Every effective route. FastAPI >= 0.160 keeps included routers as
    wrappers in `app.routes`, so iterating it directly finds nothing and
    every parametrized isolation test below would silently run zero cases."""
    return [context.route for context in iter_route_contexts(_isolation_app().routes)]


def _get_routes_without_path_params() -> list[str]:
    paths = {
        r.path
        for r in _isolation_routes()
        if "GET" in getattr(r, "methods", ())
        and "{" not in r.path
        and not r.path.startswith(_PUBLIC_PREFIXES)
    }
    return sorted(paths)


GET_PATHS = _get_routes_without_path_params()


def test_route_enumeration_is_not_vacuous():
    assert "/api/v1/projects" in GET_PATHS
    assert len(GET_PATHS) > 20


@pytest.mark.parametrize("path", GET_PATHS)
def test_get_route_refuses_member_of_a_asking_for_b(world, path):
    client = TestClient(_isolation_app())

    resp = client.get(path, params={"namespace": NS_B}, headers=_jwt(world))

    assert not 200 <= resp.status_code < 300, f"{path} answered {resp.status_code} for a non-member"
    assert _tenant_dbs(world) == [], f"{path} opened {_tenant_dbs(world)} before refusing"


@pytest.mark.parametrize("path", GET_PATHS)
def test_get_route_refuses_api_token_of_a_asking_for_b(world, path):
    client = TestClient(_isolation_app())

    resp = client.get(path, headers={"X-API-Token": API_TOKEN, "X-Namespace": NS_B})

    assert not 200 <= resp.status_code < 300, (
        f"{path} answered {resp.status_code} for a foreign token"
    )
    assert _tenant_dbs(world) == [], f"{path} opened {_tenant_dbs(world)} before refusing"


def _other_routes() -> list[tuple[str, str]]:
    """(method, path) for every non-GET route and every route with path
    parameters, the parameters filled in: `{namespace}` with the other
    namespace, anything else with "1" (valid for both int and str)."""
    found = set()
    for route in _isolation_routes():
        path = getattr(route, "path", "")
        if path.startswith(_PUBLIC_PREFIXES):
            continue
        for method in getattr(route, "methods", ()) or ():
            if method in ("HEAD", "OPTIONS") or (method == "GET" and "{" not in path):
                continue
            filled = re.sub(r"\{namespace\}", NS_B, path)
            filled = re.sub(r"\{[^}]+\}", "1", filled)
            found.add((method, filled))
    return sorted(found)


OTHER_ROUTES = _other_routes()


def test_other_route_enumeration_is_not_vacuous():
    methods = {method for method, _ in OTHER_ROUTES}
    assert {"POST", "DELETE", "GET"} <= methods
    assert len(OTHER_ROUTES) > 50


@pytest.mark.parametrize(("method", "path"), OTHER_ROUTES)
def test_route_refuses_member_of_a_asking_for_b(world, method, path):
    client = TestClient(_isolation_app())

    resp = client.request(method, path, params={"namespace": NS_B}, headers=_jwt(world))

    # The auth refusal itself, not a body or parameter error that would hide
    # whether the namespace check ran at all.
    assert resp.status_code == 404, f"{method} {path} answered {resp.status_code} for a non-member"
    assert _tenant_dbs(world) == [], f"{method} {path} opened {_tenant_dbs(world)} before refusing"
