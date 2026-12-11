import threading

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from shared.models.User import User
from shared.security import auth as auth_module


@pytest.fixture
def auth_user(root_db):
    user = User(
        name="auth-user",
        email="auth@example.com",
        password="hashed-password",
        email_verified=True,
        token_version=0,
    )
    root_db.add(user)
    root_db.commit()
    root_db.refresh(user)
    return user


@pytest.mark.unit
class TestDecodeJwtToken:
    def test_decode_jwt_token_returns_payload_for_valid_token(self, mocker, make_token, secret_key):
        auth_module.configure_auth(secret_key)
        token = make_token(user_id=123, token_version=4)
        mocker.patch("shared.security.jwt.is_token_blacklisted", return_value=False)

        payload = auth_module.decode_jwt_token(token)

        assert payload["id"] == 123
        assert payload["tv"] == 4
        assert payload["jti"]

    def test_decode_jwt_token_rejects_expired_token(self, mocker, secret_key):
        auth_module.configure_auth(secret_key)
        mocker.patch("shared.security.auth.jwt.decode", side_effect=jwt.ExpiredSignatureError)

        with pytest.raises(HTTPException) as exc_info:
            auth_module.decode_jwt_token("expired-token")

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Token has expired"

    def test_decode_jwt_token_rejects_invalid_token(self, secret_key):
        auth_module.configure_auth(secret_key)

        with pytest.raises(HTTPException) as exc_info:
            auth_module.decode_jwt_token("not-a-jwt")

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Invalid token"

    def test_decode_jwt_token_rejects_blacklisted_token(self, mocker, make_token, secret_key):
        auth_module.configure_auth(secret_key)
        token = make_token(user_id=5)
        mocker.patch("shared.security.jwt.is_token_blacklisted", return_value=True)

        with pytest.raises(HTTPException) as exc_info:
            auth_module.decode_jwt_token(token)

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Token has been revoked"


@pytest.mark.unit
class TestGetCurrentUser:
    @pytest.mark.asyncio
    async def test_get_current_user_runs_sync_io_off_the_event_loop(
        self, mocker, root_db, auth_user, make_token, secret_key
    ):
        auth_module.configure_auth(secret_key)
        token = make_token(auth_user.id, auth_user.token_version)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        event_loop_thread_id = threading.get_ident()
        observed: dict[str, int] = {}

        real_get = root_db.get

        def _tracked_db_get(*args, **kwargs):
            observed["db"] = threading.get_ident()
            return real_get(*args, **kwargs)

        def _tracked_blacklist_check(*_args, **_kwargs):
            observed["redis"] = threading.get_ident()
            return False

        mocker.patch.object(root_db, "get", side_effect=_tracked_db_get)
        mocker.patch(
            "shared.security.jwt.is_token_blacklisted",
            side_effect=_tracked_blacklist_check,
        )

        user = await auth_module.get_current_user(credentials=credentials, db=root_db)

        assert user.id == auth_user.id
        assert observed["db"] != event_loop_thread_id
        assert observed["redis"] != event_loop_thread_id

    @pytest.mark.asyncio
    async def test_get_current_user_returns_authenticated_user(
        self, mocker, root_db, auth_user, make_token, secret_key
    ):
        auth_module.configure_auth(secret_key)
        token = make_token(auth_user.id, auth_user.token_version)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        mocker.patch("shared.security.jwt.is_token_blacklisted", return_value=False)

        user = await auth_module.get_current_user(credentials=credentials, db=root_db)

        assert user.id == auth_user.id
        assert user.email == auth_user.email

    @pytest.mark.asyncio
    async def test_get_current_user_rejects_missing_credentials(self, root_db):
        with pytest.raises(HTTPException) as exc_info:
            await auth_module.get_current_user(credentials=None, db=root_db)

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Token not found in request's header"

    @pytest.mark.asyncio
    async def test_get_current_user_rejects_unknown_user(
        self, mocker, root_db, make_token, secret_key
    ):
        auth_module.configure_auth(secret_key)
        token = make_token(user_id=9999)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        mocker.patch("shared.security.jwt.is_token_blacklisted", return_value=False)

        with pytest.raises(HTTPException) as exc_info:
            await auth_module.get_current_user(credentials=credentials, db=root_db)

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "User not found"

    @pytest.mark.asyncio
    async def test_get_current_user_rejects_token_version_mismatch(
        self, mocker, root_db, auth_user, make_token, secret_key
    ):
        auth_module.configure_auth(secret_key)
        token = make_token(auth_user.id, auth_user.token_version + 1)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        mocker.patch("shared.security.jwt.is_token_blacklisted", return_value=False)

        with pytest.raises(HTTPException) as exc_info:
            await auth_module.get_current_user(credentials=credentials, db=root_db)

        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Session invalidated — please log in again"

    @pytest.mark.asyncio
    async def test_get_current_user_rejects_partial_2fa_token(
        self, mocker, root_db, auth_user, secret_key
    ):
        from shared.security.jwt import create_partial_jwt_token

        auth_module.configure_auth(secret_key)
        token, _ = create_partial_jwt_token(auth_user.id, secret_key)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        mocker.patch("shared.security.jwt.is_token_blacklisted", return_value=False)

        with pytest.raises(HTTPException) as exc_info:
            await auth_module.get_current_user(credentials=credentials, db=root_db)

        assert exc_info.value.status_code == 401

    @pytest.mark.asyncio
    async def test_get_current_user_rejects_token_without_version_claim(
        self, mocker, root_db, auth_user, secret_key
    ):
        auth_module.configure_auth(secret_key)
        token = jwt.encode({"id": auth_user.id, "jti": "x"}, secret_key, "HS256")
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        mocker.patch("shared.security.jwt.is_token_blacklisted", return_value=False)

        with pytest.raises(HTTPException) as exc_info:
            await auth_module.get_current_user(credentials=credentials, db=root_db)

        assert exc_info.value.status_code == 401

    @pytest.mark.asyncio
    async def test_get_current_user_logs_pool_timeout_context(
        self, mocker, root_db, auth_user, make_token, secret_key
    ):
        auth_module.configure_auth(secret_key)
        token = make_token(auth_user.id, auth_user.token_version)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        mocker.patch("shared.security.jwt.is_token_blacklisted", return_value=False)
        timeout_error = SQLAlchemyTimeoutError("pool exhausted")
        mocker.patch.object(root_db, "get", side_effect=timeout_error)
        warning = mocker.patch.object(auth_module.logger, "warning")

        with pytest.raises(SQLAlchemyTimeoutError):
            await auth_module.get_current_user(credentials=credentials, db=root_db)

        assert warning.call_count == 1
        assert warning.call_args.args[0] == "db.pool_timeout"


@pytest.mark.unit
class TestConfigureAuth:
    def test_configure_auth_sets_global_config(self):
        auth_module.configure_auth("secret-1", "internal-2")

        assert auth_module.auth_config.secret_key == "secret-1"
        assert auth_module.auth_config.internal_shared_secret == "internal-2"
