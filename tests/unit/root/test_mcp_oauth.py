"""MCP OAuth: register → authorize → consent (one namespace) → token → refresh → revoke,
plus "Edit access" (the generic token update) on an existing connection."""

import base64
import hashlib
import json
import secrets
from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from root.dependencies import get_root_db
from root.routes.v1.mcp_oauth import build_mcp_auth_routes
from root.routes.v1.mcp_oauth import router as mcp_oauth_router
from root.routes.v1.token_management import router as token_management_router
from shared.models.APIToken import APIToken
from shared.models.Namespace import Namespace
from shared.security.auth import configure_auth, get_root_db_session
from shared.security.tokens import hash_token

pytestmark = pytest.mark.unit

REDIRECT_URI = "http://127.0.0.1:33418/callback"
# What the user's roles allow per namespace: wide in "teamone", narrow in "prod"
# (no hosts) — a consent must never exceed the chosen namespace's.
ROLES = {
    "teamone": {
        "plays": ["read", "write", "delete"],
        "runs": ["read", "write"],
        "hosts": ["read"],
        "credentials": ["read", "write", "delete"],
    },
    "prod": {"plays": ["read"], "runs": ["read"]},
}
CHOICE = {"plays": ["read", "write"], "runs": ["read"], "hosts": ["read"]}


class FakeRedis:
    def __init__(self):
        self.store: dict[str, bytes] = {}

    def setex(self, key, _ttl, value):
        self.store[key] = value.encode() if isinstance(value, str) else value

    def get(self, key):
        return self.store.get(key)

    def getdel(self, key):
        return self.store.pop(key, None)


@pytest.fixture
def client(root_db, root_engine, sample_user, secret_key, monkeypatch):
    monkeypatch.setenv("FERNET_SECRET_KEY", Fernet.generate_key().decode())
    configure_auth(secret_key, "test-internal-secret")
    ids = {}
    for name in ROLES:
        namespace = Namespace(name=name, createdBy=sample_user.name)
        root_db.add(namespace)
        sample_user.namespaces.append(namespace)
        root_db.commit()
        ids[name] = namespace.id

    make_session = sessionmaker(bind=root_engine)

    @contextmanager
    def _scope(_db_name):
        session = make_session()
        try:
            yield session
        finally:
            session.close()

    limiter = MagicMock()
    limiter.return_value.check.return_value = (True, 100, 0)
    redis = FakeRedis()
    with (
        patch("root.services.mcp_oauth_provider.session_scope", _scope),
        patch("root.services.mcp_oauth_provider.get_redis", return_value=redis),
        patch("root.routes.v1.mcp_oauth.rate_limit_core.RateLimiter", limiter),
        patch(
            "root.services.api_token_issue.get_namespace_token_permissions",
            side_effect=lambda _u, ns: ROLES[ns.name],
        ),
        patch(
            "root.routes.v1.token_management.get_namespace_token_permissions",
            side_effect=lambda _u, ns: ROLES[ns.name],
        ),
    ):
        app = FastAPI()
        app.include_router(mcp_oauth_router)
        app.include_router(token_management_router)
        app.router.routes.extend(build_mcp_auth_routes())
        app.dependency_overrides[get_root_db_session] = lambda: root_db
        app.dependency_overrides[get_root_db] = lambda: root_db
        with TestClient(app) as test_client:
            test_client.ns = ids
            yield test_client


def _register(client) -> str:
    response = client.post(
        "/register",
        json={
            "redirect_uris": [REDIRECT_URI],
            "token_endpoint_auth_method": "none",
            "client_name": "Claude Code",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["client_id"]


def _authorize(client, client_id: str) -> tuple[str, str]:
    """Start a login; return (request_id, code_verifier)."""
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    response = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "st4te",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    location = urlparse(response.headers["location"])
    assert location.path == "/authentication/mcp/consent"
    return parse_qs(location.query)["request"][0], verifier


def _approve(client, request_id, auth_headers, **choice):
    body = {"approve": True, "namespace_id": client.ns["teamone"], "permissions": CHOICE, **choice}
    return client.post(f"/api/v1/oauth/mcp/requests/{request_id}", json=body, headers=auth_headers)


def _exchange(client, client_id, code, verifier):
    return client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": client_id,
            "code_verifier": verifier,
        },
    )


def _login(client, auth_headers, **choice):
    client_id = _register(client)
    request_id, verifier = _authorize(client, client_id)
    response = _approve(client, request_id, auth_headers, **choice)
    assert response.status_code == 200, response.text
    code = parse_qs(urlparse(response.json()["redirect_url"]).query)["code"][0]
    return client_id, code, verifier


def _grant_row(client, root_db, auth_headers, **choice) -> APIToken:
    client_id, code, verifier = _login(client, auth_headers, **choice)
    access_token = _exchange(client, client_id, code, verifier).json()["access_token"]
    return root_db.query(APIToken).filter_by(token_hash=hash_token(access_token)).one()


def _rejects(client, auth_headers, **choice) -> int:
    request_id, _ = _authorize(client, _register(client))
    return _approve(client, request_id, auth_headers, **choice).status_code


# ── Consent ──────────────────────────────────────────────────────


def test_consent_describes_the_client(client, auth_headers):
    request_id, _ = _authorize(client, _register(client))
    body = client.get(f"/api/v1/oauth/mcp/requests/{request_id}", headers=auth_headers).json()
    assert body == {"client_name": "Claude Code", "redirect_host": "127.0.0.1:33418"}


def test_full_login_issues_a_grant_in_the_chosen_namespace(client, root_db, auth_headers):
    row = _grant_row(client, root_db, auth_headers)
    assert row.namespace_id == client.ns["teamone"]
    assert row.permissions == CHOICE
    assert row.name == "MCP: Claude Code"


def test_more_than_the_role_allows_in_that_namespace_is_rejected(client, auth_headers):
    # prod's role has no hosts: the connection can't be given it there.
    assert _rejects(client, auth_headers, namespace_id=client.ns["prod"]) == 403


def test_a_choice_that_grants_nothing_is_rejected(client, auth_headers):
    assert _rejects(client, auth_headers, permissions={}) == 400


def test_a_namespace_the_user_is_not_in_is_rejected(client, auth_headers):
    assert _rejects(client, auth_headers, namespace_id=9999) == 403


def test_deny_redirects_with_access_denied(client, auth_headers):
    request_id, _ = _authorize(client, _register(client))
    response = client.post(
        f"/api/v1/oauth/mcp/requests/{request_id}", json={"approve": False}, headers=auth_headers
    )
    query = parse_qs(urlparse(response.json()["redirect_url"]).query)
    assert query == {"error": ["access_denied"], "state": ["st4te"]}
    # The request is consumed: answering again fails.
    assert _approve(client, request_id, auth_headers).status_code == 404


def test_consent_requires_session(client):
    request_id, _ = _authorize(client, _register(client))
    assert client.get(f"/api/v1/oauth/mcp/requests/{request_id}").status_code == 401


# ── OAuth mechanics ──────────────────────────────────────────────


def test_code_is_single_use(client, auth_headers):
    client_id, code, verifier = _login(client, auth_headers)
    assert _exchange(client, client_id, code, verifier).status_code == 200
    reused = _exchange(client, client_id, code, verifier)
    assert reused.status_code == 400
    assert reused.json()["error"] == "invalid_grant"


def test_wrong_pkce_verifier_is_rejected(client, auth_headers):
    client_id, code, _ = _login(client, auth_headers)
    response = _exchange(client, client_id, code, "wrong-verifier-" + "x" * 40)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_unregistered_redirect_uri_is_rejected(client):
    client_id = _register(client)
    response = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://evil.example/cb",
            "code_challenge": "x" * 43,
            "code_challenge_method": "S256",
        },
        follow_redirects=False,
    )
    assert response.status_code == 400


def test_refresh_rotates_and_old_refresh_token_dies(client, root_db, auth_headers):
    client_id, code, verifier = _login(client, auth_headers)
    first = _exchange(client, client_id, code, verifier).json()

    def _refresh(token):
        return client.post(
            "/token",
            data={"grant_type": "refresh_token", "refresh_token": token, "client_id": client_id},
        )

    second = _refresh(first["refresh_token"])
    assert second.status_code == 200, second.text
    assert second.json()["access_token"] != first["access_token"]
    assert _refresh(first["refresh_token"]).status_code == 400
    assert root_db.query(APIToken).filter_by(oauth_client_id=client_id).count() == 1


def test_revoke_deactivates_grant(client, root_db, auth_headers):
    client_id, code, verifier = _login(client, auth_headers)
    tokens = _exchange(client, client_id, code, verifier).json()
    # The SDK's revocation form model requires the client_secret field, even empty.
    response = client.post(
        "/revoke",
        data={"token": tokens["access_token"], "client_id": client_id, "client_secret": ""},
    )
    assert response.status_code == 200
    row = root_db.query(APIToken).filter_by(oauth_client_id=client_id).one()
    root_db.refresh(row)
    assert row.is_active is False


# ── Edit access ──────────────────────────────────────────────────


def test_edit_access_updates_permissions_within_the_role(client, root_db, auth_headers):
    row = _grant_row(client, root_db, auth_headers)

    def put(permissions):
        return client.put(
            f"/api/v1/tokens/{row.id}",
            data={"permissions": json.dumps(permissions)},
            headers=auth_headers,
        )

    assert put({"plays": ["read"]}).status_code == 200
    root_db.refresh(row)
    assert row.permissions == {"plays": ["read"]}
    # Still capped by the role in the token's namespace.
    assert put({"hosts": ["read", "write"]}).status_code == 403
