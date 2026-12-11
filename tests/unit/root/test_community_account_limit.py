"""community_password_limit on its own: no RateLimitDep, no route, just the limiter."""

import pytest
from fastapi import HTTPException
from redis.exceptions import RedisError

from root.routes.v1 import account
from shared.cache import rate_limit_core

pytestmark = pytest.mark.unit


@pytest.fixture
def limiter(monkeypatch):
    counts: dict[str, int] = {}

    class Fake:
        def check(self, key, limit, window):
            counts[key] = counts.get(key, 0) + 1
            return counts[key] <= limit, limit, 60

    monkeypatch.setattr(rate_limit_core, "RateLimiter", Fake)
    return counts


def test_five_attempts_per_user_then_429(limiter):
    for _ in range(5):
        account.community_password_limit(7)
    with pytest.raises(rate_limit_core.RateLimitExceeded):
        account.community_password_limit(7)
    account.community_password_limit(8)  # another user has their own budget
    assert set(limiter) == {"pwconfirm-user:7", "pwconfirm-user:8"}


def test_redis_down_fails_closed(monkeypatch):
    class Down:
        def check(self, *a):
            raise RedisError("down")

    monkeypatch.setattr(rate_limit_core, "RateLimiter", Down)
    with pytest.raises(HTTPException) as exc:
        account.community_password_limit(7)
    assert exc.value.status_code == 503
