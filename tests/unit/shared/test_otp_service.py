import json

import pytest

from shared.security import otp as otp_service


@pytest.mark.unit
class TestGenerateOtp:
    def test_generate_otp_stores_code_and_cooldown(self, mocker, mock_redis):
        mocker.patch("shared.security.otp.get_redis", return_value=mock_redis)
        mocker.patch("shared.security.otp._generate_code", return_value="123456")

        code = otp_service.generate_otp(
            "login",
            "User@example.com",
            user_id=42,
            extra={"flow": "login"},
            bypass_cooldown=True,
        )

        otp_key = otp_service._key("login", "User@example.com")
        cooldown_key = otp_service._cooldown_key("login", "User@example.com")
        payload = json.loads(mock_redis._store[otp_key])

        assert code == "123456"
        assert payload == {
            "code": "123456",
            "user_id": 42,
            "extra": {"flow": "login"},
            "attempts": 0,
        }
        assert mock_redis._store[cooldown_key] == "1"


@pytest.mark.unit
class TestVerifyOtp:
    def test_verify_otp_returns_payload_and_invalidates_code(self, mocker, mock_redis):
        mocker.patch("shared.security.otp.get_redis", return_value=mock_redis)
        mocker.patch("shared.security.otp._generate_code", return_value="654321")
        code = otp_service.generate_otp("login", "user@example.com", bypass_cooldown=True)

        payload = otp_service.verify_otp("login", "user@example.com", code)

        assert payload["code"] == "654321"
        assert otp_service._key("login", "user@example.com") not in mock_redis._store

    def test_same_code_cannot_be_verified_twice(self, mocker, mock_redis):
        """Single-use is enforced by an atomic compare-and-delete. A plain GET
        then DELETE would let two requests racing across replicas both succeed
        with one code."""
        mocker.patch("shared.security.otp.get_redis", return_value=mock_redis)
        mocker.patch("shared.security.otp._generate_code", return_value="654321")
        code = otp_service.generate_otp("login", "user@example.com", bypass_cooldown=True)

        otp_service.verify_otp("login", "user@example.com", code)

        with pytest.raises(ValueError):
            otp_service.verify_otp("login", "user@example.com", code)

    def test_losing_the_consume_race_is_rejected(self, mocker, mock_redis):
        """When another replica consumes the code between our read and our
        delete, the compare-and-delete returns 0 and we must not hand out a
        payload."""
        mocker.patch("shared.security.otp.get_redis", return_value=mock_redis)
        mocker.patch("shared.security.otp._generate_code", return_value="654321")
        code = otp_service.generate_otp("login", "user@example.com", bypass_cooldown=True)
        mock_redis.register_script = lambda _script: lambda keys=(), args=(), client=None: 0

        with pytest.raises(ValueError):
            otp_service.verify_otp("login", "user@example.com", code)

    def test_verify_otp_tracks_failed_attempts(self, mocker, mock_redis):
        key = otp_service._key("login", "user@example.com")
        mock_redis._store[key] = json.dumps(
            {"code": "111111", "user_id": None, "extra": {}, "attempts": 0}
        )
        mock_redis.ttl.return_value = 45
        mocker.patch("shared.security.otp.get_redis", return_value=mock_redis)

        with pytest.raises(ValueError) as exc_info:
            otp_service.verify_otp("login", "user@example.com", "000000")

        assert str(exc_info.value) == "Invalid code — 2 attempts remaining"
        assert mock_redis._store[f"{key}:attempts"] == 1

    def test_guesses_past_the_limit_fail_even_with_the_right_code(self, mocker, mock_redis):
        """Each guess takes its own number from INCR before comparing, so
        parallel guesses can't all pass as the first try."""
        key = otp_service._key("login", "user@example.com")
        mock_redis._store[key] = json.dumps(
            {"code": "111111", "user_id": None, "extra": {}, "attempts": 0}
        )
        mocker.patch("shared.security.otp.get_redis", return_value=mock_redis)
        mock_redis._store[f"{key}:attempts"] = 3  # three guesses already counted

        with pytest.raises(ValueError, match="Too many failed attempts"):
            otp_service.verify_otp("login", "user@example.com", "111111")
        assert key not in mock_redis._store


@pytest.mark.unit
class TestInvalidateOtp:
    def test_invalidate_otp_removes_code_and_cooldown(self, mocker, mock_redis):
        mocker.patch("shared.security.otp.get_redis", return_value=mock_redis)
        mocker.patch("shared.security.otp._generate_code", return_value="222222")
        otp_service.generate_otp("password-change", "user@example.com", bypass_cooldown=True)

        otp_service.invalidate_otp("password-change", "user@example.com")

        assert otp_service._key("password-change", "user@example.com") not in mock_redis._store
        assert (
            otp_service._cooldown_key("password-change", "user@example.com")
            not in mock_redis._store
        )
