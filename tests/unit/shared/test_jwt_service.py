import time
from datetime import datetime, timedelta
from unittest.mock import sentinel

import jwt
import pytest
from freezegun import freeze_time

from shared.security import jwt as jwt_service


@pytest.mark.unit
class TestCreateJwtToken:
    @freeze_time("2025-01-01 12:00:00")
    def test_create_jwt_token_returns_expected_claims(self, monkeypatch, secret_key):
        monkeypatch.setenv("JWT_EXPIRATION_MINUTES", "15")

        token, exp_ms = jwt_service.create_jwt_token(42, secret_key, token_version=3)
        payload = jwt.decode(token, secret_key, algorithms=["HS256"])
        expected_exp = int((datetime.now() + timedelta(minutes=15)).timestamp())

        assert payload["id"] == 42
        assert payload["tv"] == 3
        assert payload["jti"]
        assert payload["exp"] == expected_exp
        assert exp_ms == expected_exp * 1000


@pytest.mark.unit
class TestCreatePartialJwtToken:
    @freeze_time("2025-01-01 12:00:00")
    def test_create_partial_jwt_token_is_short_lived_and_scoped(self, secret_key):
        token, exp_ms = jwt_service.create_partial_jwt_token(7, secret_key)
        payload = jwt.decode(token, secret_key, algorithms=["HS256"])
        expected_exp = int((datetime.now() + timedelta(minutes=5)).timestamp())

        assert payload["id"] == 7
        assert payload["scope"] == "2fa"
        assert payload["jti"]
        assert payload["exp"] == expected_exp
        assert exp_ms == expected_exp * 1000


@pytest.mark.unit
class TestJwtBlacklist:
    def test_is_token_blacklisted_checks_redis(self, mocker, mock_redis):
        mocker.patch("redis.Redis", return_value=mock_redis)
        mocker.patch("shared.cache.client.RedisManager.get_pool", return_value=sentinel.pool)
        mock_redis._store["tauto:jwt_blacklist:abc123"] = "1"

        assert jwt_service.is_token_blacklisted("abc123") is True
        mock_redis.get.assert_called_once_with("tauto:jwt_blacklist:abc123")

    def test_a_delayed_revocation_only_applies_once_due(self, mocker, mock_redis):
        """A refreshed token keeps working for requests already in flight."""
        mocker.patch("redis.Redis", return_value=mock_redis)
        mocker.patch("shared.cache.client.RedisManager.get_pool", return_value=sentinel.pool)
        mock_redis._store["tauto:jwt_blacklist:soon"] = str(time.time() + 30)
        mock_redis._store["tauto:jwt_blacklist:past"] = str(time.time() - 1)

        assert jwt_service.is_token_blacklisted("soon") is False
        assert jwt_service.is_token_blacklisted("past") is True

    @freeze_time("2025-01-01 12:00:00")
    def test_blacklist_token_stores_token_jti_in_redis(
        self, monkeypatch, mocker, mock_redis, secret_key
    ):
        monkeypatch.setenv("JWT_EXPIRATION_MINUTES", "10")
        token, _ = jwt_service.create_jwt_token(11, secret_key, token_version=2)
        payload = jwt.decode(token, secret_key, algorithms=["HS256"])

        mocker.patch("redis.Redis", return_value=mock_redis)
        mocker.patch("shared.cache.client.RedisManager.get_pool", return_value=sentinel.pool)

        assert jwt_service.blacklist_token(token, secret_key) is True
        mock_redis.setex.assert_called_once_with(
            f"tauto:jwt_blacklist:{payload['jti']}",
            payload["exp"] - int(datetime.now().timestamp()),
            "1",
        )
