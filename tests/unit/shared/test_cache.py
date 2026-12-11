import pytest

from shared.cache import NamespaceCache, RedisCache


@pytest.mark.unit
class TestRedisCache:
    def test_set_and_get_round_trip_json_values(self, mocker, mock_redis):
        def _setex(key, ttl, value):
            mock_redis._store[key] = value.encode("utf-8")
            return True

        def _get(key):
            return mock_redis._store.get(key)

        mock_redis.setex.side_effect = _setex
        mock_redis.get.side_effect = _get
        mocker.patch("shared.cache.decorators.get_redis", return_value=mock_redis)

        cache = RedisCache()

        assert cache.set("user:1", {"name": "Jane", "roles": ["admin"]}, ttl=60) is True
        assert cache.get("user:1") == {"name": "Jane", "roles": ["admin"]}
        assert "tauto:cache:user:1" in mock_redis._store


@pytest.mark.unit
class TestNamespaceCache:
    """The one live consumer of RedisCache.

    Caches each user's namespace list in Redis — shared by every replica, so the
    invalidation the membership routes fire is seen fleet-wide rather than only
    by the replica that handled the mutation.
    """

    def test_user_namespaces_round_trip_and_invalidate(self, mocker, mock_redis):
        def _setex(key, ttl, value):
            mock_redis._store[key] = value.encode("utf-8")
            return True

        def _delete(*keys):
            deleted = 0
            for key in keys:
                if key in mock_redis._store:
                    deleted += 1
                    mock_redis._store.pop(key)
            return deleted

        mock_redis.setex.side_effect = _setex
        mock_redis.get.side_effect = lambda key: mock_redis._store.get(key)
        mock_redis.delete.side_effect = _delete
        mocker.patch("shared.cache.decorators.get_redis", return_value=mock_redis)

        assert NamespaceCache.set_user_namespaces(1, ["alpha", "beta"]) is True
        assert NamespaceCache.get_user_namespaces(1) == ["alpha", "beta"]

        assert NamespaceCache.invalidate_user(1) is True
        assert NamespaceCache.get_user_namespaces(1) is None
