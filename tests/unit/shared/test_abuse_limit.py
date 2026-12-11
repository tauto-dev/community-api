"""create_abuse_limit: 429 over the cap, keyed as asked, open on a Redis outage."""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from shared.cache import rate_limit_core
from shared.cache.rate_limit_deps import by_namespace, create_abuse_limit

pytestmark = pytest.mark.unit


@pytest.fixture
def client_with(monkeypatch):
    keys: list[str] = []

    def make(result):
        def check(_self, key, limit, window):
            keys.append(key)
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(rate_limit_core.RateLimiter, "__init__", lambda _self: None)
        monkeypatch.setattr(rate_limit_core.RateLimiter, "check", check)
        app = FastAPI()
        limit = create_abuse_limit("t", limit=2, key=by_namespace)

        @app.post("/run", dependencies=[Depends(limit)])
        def run():
            return {"ok": True}

        return TestClient(app), keys

    return make


def test_over_the_cap_is_429_with_retry_after(client_with):
    client, _ = client_with((False, 0, 17))

    response = client.post("/run?namespace=teamone")

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "17"


def test_keyed_by_namespace(client_with):
    client, keys = client_with((True, 1, 0))

    assert client.post("/run?namespace=teamone").status_code == 200
    assert keys == ["t:teamone"]


def test_redis_outage_lets_the_request_through(client_with):
    client, _ = client_with(RedisConnectionError("down"))

    assert client.post("/run?namespace=teamone").status_code == 200
