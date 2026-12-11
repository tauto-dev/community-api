"""Security checks backed by Redis refuse, rather than allow, when Redis is down."""

from unittest.mock import MagicMock

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from shared.cache import rate_limit_core, rate_limit_deps
from shared.cache.rate_limit_middleware import RateLimitMiddleware
from shared.security import jwt as jwt_service
from shared.security import sso_verification

pytestmark = pytest.mark.unit


@pytest.fixture
def redis_down(monkeypatch):
    broken = MagicMock()
    for name in ("eval", "evalsha", "exists", "get", "register_script"):
        getattr(broken, name).side_effect = RedisConnectionError("down")
    monkeypatch.setattr(rate_limit_core, "get_redis", lambda: broken)
    monkeypatch.setattr("redis.Redis", lambda **_kw: broken)
    return broken


def test_limiter_check_raises_instead_of_allowing(redis_down):
    with pytest.raises(RedisConnectionError):
        rate_limit_core.RateLimiter().check("login:1.2.3.4", 5, 60)


def test_sign_in_limit_refuses_during_an_outage(redis_down):
    app = FastAPI()

    @app.post("/login", dependencies=[Depends(rate_limit_deps.rate_limit_api)])
    def login():
        return {"ok": True}

    assert TestClient(app).post("/login").status_code == 503


def test_global_middleware_stays_open_during_an_outage(redis_down):
    app = FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    app.add_middleware(RateLimitMiddleware)

    assert TestClient(app).get("/ping").status_code == 200


def test_revoked_token_check_refuses_during_an_outage(redis_down):
    with pytest.raises(HTTPException) as exc:
        jwt_service.is_token_blacklisted("abc")
    assert exc.value.status_code == 503


def test_sso_gate_denies_during_an_outage(redis_down):
    assert sso_verification.is_sso_verified(1, "acme") is False
