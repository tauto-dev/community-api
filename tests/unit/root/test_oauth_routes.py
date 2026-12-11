"""Route tests for the front-driven root OAuth flow (root/routes/v1/oauth.py).

The authlib client and Redis are stubbed; the session is a plain dict injected
into the ASGI scope so tests can read what ``finish`` left for token refresh.
"""

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from root.routes.v1 import oauth as oauth_routes
from root.services import oauth_login
from shared.cache import NamespaceCache
from shared.cache.rate_limit_deps import rate_limit_api

pytestmark = pytest.mark.unit

CALLBACK = "http://front/authentication/oauth/google/callback"


class _FakeRedis:
    def __init__(self):
        self.data = {}

    def set(self, key, value, ex=None):
        self.data[key] = value

    def getdel(self, key):
        return self.data.pop(key, None)


class _Client:
    def __init__(self, claims, error=None):
        self.claims, self.calls, self.error = claims, [], error

    async def create_authorization_url(self, redirect_uri):
        self.calls.append(("authorize", redirect_uri))
        return {
            "url": "https://idp/authorize",
            "state": "state-123",
            "code_verifier": "v",
            "nonce": "n",
        }

    async def fetch_access_token(self, **kwargs):
        self.calls.append(("token", kwargs))
        if self.error:
            raise self.error
        return {"id_token": "x"}

    async def parse_id_token(self, _token, nonce, claims_options):
        self.calls.append(("id_token", nonce))
        return self.claims


class _SessionScope:
    def __init__(self, app, data):
        self.app, self.data = app, data

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope["session"] = self.data
        await self.app(scope, receive, send)


@pytest.fixture
def session():
    return {}


@pytest.fixture
def make_client(monkeypatch, root_db, sample_user, secret_key, session):
    async def find_user(*_args):
        return sample_user, False

    monkeypatch.setattr(
        oauth_routes, "_PROVIDERS", {"google": {"name": "Google", "provider_type": "google"}}
    )
    monkeypatch.setattr(oauth_login, "find_or_create_user_with_retry", find_user)
    monkeypatch.setattr(oauth_login, "get_db_session", lambda _name: iter([root_db]))
    monkeypatch.setattr(NamespaceCache, "invalidate_user", lambda _uid: None)
    redis = _FakeRedis()
    monkeypatch.setattr(oauth_routes, "get_redis", lambda: redis)

    def build(claims=None, error=None):
        claims = {"email": sample_user.email, "email_verified": True, "name": "T", "sub": "1"} | (
            claims or {}
        )
        idp = _Client(claims, error)
        monkeypatch.setattr(oauth_routes.oauth, "create_client", lambda _p: idp)
        app = FastAPI()
        app.state.secret_key = secret_key
        app.state.frontend_url = "http://front"
        app.include_router(oauth_routes.router)
        app.dependency_overrides[rate_limit_api] = lambda: True
        app.add_middleware(_SessionScope, data=session)
        return TestClient(app), idp

    return build


def _finish(client, state="state-123", provider="google"):
    return client.post(
        f"/api/v1/auth/oauth/{provider}/finish", json={"code": "abc", "state": state}
    )


def test_start_sends_the_provider_back_to_the_front(make_client):
    client, idp = make_client()

    body = client.post("/api/v1/auth/oauth/google/start").json()

    assert body == {"authorization_url": "https://idp/authorize", "state": "state-123"}
    assert idp.calls == [("authorize", CALLBACK)]


def test_finish_signs_in_with_pkce_and_nonce_and_opens_the_session(
    make_client, session, sample_user
):
    client, idp = make_client()
    client.post("/api/v1/auth/oauth/google/start")

    resp = _finish(client)

    assert resp.status_code == 200
    assert resp.json()["username"] == sample_user.name
    assert resp.json()["jwt"] or resp.json()["requires_2fa"] or resp.json()["requires_2fa_setup"]
    token_call = next(kwargs for name, kwargs in idp.calls if name == "token")
    assert token_call == {"redirect_uri": CALLBACK, "code": "abc", "code_verifier": "v"}
    assert ("id_token", "n") in idp.calls
    # Token refresh and logout (tenant SSO included) read the session's user.
    assert session["user_id"] == sample_user.id


def test_state_is_single_use(make_client):
    client, _ = make_client()
    client.post("/api/v1/auth/oauth/google/start")

    assert _finish(client).status_code == 200
    assert _finish(client).status_code == 401


def test_unknown_state_is_refused(make_client):
    client, _ = make_client()
    client.post("/api/v1/auth/oauth/google/start")

    resp = _finish(client, state="forged-state")

    assert resp.status_code == 401
    assert resp.json()["detail"] == "OAuth session expired. Please try again."


def test_unverified_email_is_refused(make_client, session):
    client, _ = make_client({"email_verified": False})
    client.post("/api/v1/auth/oauth/google/start")

    assert _finish(client).status_code == 401
    assert "user_id" not in session


def test_unknown_provider_is_404(make_client):
    client, _ = make_client()

    assert client.post("/api/v1/auth/oauth/gitlab/start").status_code == 404


def test_providers_lists_the_enabled_ones(make_client):
    client, _ = make_client()

    assert client.get("/api/v1/auth/oauth/providers").json() == {
        "providers": [{"id": "google", "name": "Google", "provider_type": "google"}]
    }


def test_2fa_required_issues_no_jwt(make_client, monkeypatch):
    monkeypatch.setattr(
        oauth_login,
        "check_2fa_requirement",
        lambda *_a: {"requires_2fa": True, "partial_token": "p", "username": "testuser"},
    )
    client, _ = make_client()
    client.post("/api/v1/auth/oauth/google/start")

    body = _finish(client).json()

    assert (body["requires_2fa"], body["partial_token"], body["jwt"]) == (True, "p", None)


def test_token_exchange_errors_are_refused_without_detail(make_client, session):
    client, _ = make_client(error=httpx.ConnectError("secret internals at 10.0.0.5"))
    client.post("/api/v1/auth/oauth/google/start")

    resp = _finish(client)

    assert resp.status_code == 401
    assert resp.json()["detail"] == "Authentication failed. Please try again."
    assert "user_id" not in session
