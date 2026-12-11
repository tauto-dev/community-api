import threading

import pytest
from starlette.requests import Request

from shared.cache.rate_limit_core import RateLimiter
from shared.cache.rate_limit_deps import create_rate_limit_dependency


def _request(path: str = "/api/v1/auth/login") -> Request:
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("test", 80),
    }
    return Request(scope)


@pytest.mark.unit
class TestRateLimiterCheck:
    def test_check_allows_request_and_returns_remaining_quota(self, mocker, mock_redis):
        RateLimiter._script_sha = None
        mock_redis.script_load.return_value = "rate-limit-sha"
        mock_redis.evalsha.return_value = [1, 4, 0]
        mocker.patch("shared.cache.rate_limit_core.get_redis", return_value=mock_redis)
        mocker.patch("shared.cache.rate_limit_core.time.time", return_value=1_700_000_000)

        limiter = RateLimiter()
        allowed, remaining, retry_after = limiter.check("login:127.0.0.1", limit=5, window=300)

        assert (allowed, remaining, retry_after) == (True, 4, 0)
        mock_redis.evalsha.assert_called_once_with(
            "rate-limit-sha",
            1,
            "tauto:ratelimit:login:127.0.0.1",
            5,
            300,
            1_700_000_000,
        )

    def test_check_blocks_request_when_limit_is_exceeded(self, mocker, mock_redis):
        RateLimiter._script_sha = None
        mock_redis.script_load.return_value = "rate-limit-sha"
        mock_redis.evalsha.return_value = [0, 0, 42]
        mocker.patch("shared.cache.rate_limit_core.get_redis", return_value=mock_redis)
        mocker.patch("shared.cache.rate_limit_core.time.time", return_value=1_700_000_000)

        limiter = RateLimiter()
        allowed, remaining, retry_after = limiter.check("login:127.0.0.1", limit=5, window=300)

        assert (allowed, remaining, retry_after) == (False, 0, 42)

    @pytest.mark.asyncio
    async def test_rate_limit_dependency_runs_sync_redis_io_off_event_loop(self, mocker):
        event_loop_thread_id = threading.get_ident()
        observed: dict[str, int] = {}
        dependency = create_rate_limit_dependency(limit=5, window=300, scope="login")
        limiter = mocker.Mock()

        def _tracked_check(*_args, **_kwargs):
            observed["redis"] = threading.get_ident()
            return True, 4, 0

        limiter.check.side_effect = _tracked_check
        mocker.patch("shared.cache.rate_limit_core.RateLimiter", return_value=limiter)
        mocker.patch("shared.cache.rate_limit_core.get_client_ip", return_value="127.0.0.1")
        mocker.patch("shared.cache.rate_limit_core.time.time", return_value=1_700_000_000)

        allowed = await dependency(_request())

        assert allowed is True
        assert observed["redis"] != event_loop_thread_id
