"""Community admin password-reset links: create, redeem once, end sessions."""

import hashlib
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.routes.v1 import password_reset
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.models.User import User
from shared.models.UserTOTP import UserTOTP
from shared.security.auth import configure_auth, get_root_db_session

pytestmark = pytest.mark.unit

NEW_PW = "brand-new-pass-1"


@pytest.fixture
def env(
    community, monkeypatch, root_db, tenant_db, mock_redis, make_token, secret_key, sample_user
):
    """Caller (sample_user) holds `namespace_users:w` plus a role `admin_role`;
    helpers add a target member with chosen roles."""
    from shared.models.Namespace import Namespace

    monkeypatch.setenv("COMMUNITY_NAMESPACE", "default")
    ns = Namespace(name="default", createdBy="system")
    root_db.add(ns)
    sample_user.namespaces.append(ns)
    root_db.commit()

    manager_role = Role(name="manager", endpoints={"namespace_users": "rw", "plays": "rw"})
    tenant_db.add(manager_role)
    tenant_db.add(
        NamespaceUser(name=sample_user.name, user_id=sample_user.id, roles=[manager_role])
    )
    tenant_db.commit()

    def add_member(name, endpoints):
        u = User(name=name, email=f"{name}@x.test", password="x", email_verified=True)
        root_db.add(u)
        u.namespaces.append(ns)
        root_db.commit()
        role = Role(name=f"r-{name}", endpoints=endpoints)
        tenant_db.add(role)
        tenant_db.add(NamespaceUser(name=name, user_id=u.id, roles=[role]))
        tenant_db.commit()
        return u

    @contextmanager
    def fake_scope(_name):
        yield tenant_db

    def fake_session(_name):
        yield tenant_db

    app = FastAPI()
    app.include_router(password_reset.router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    configure_auth(secret_key, "test-internal-secret")
    with (
        patch("root.services.password_reset.session_scope", side_effect=fake_scope),
        patch("root.services.password_reset.get_redis", return_value=mock_redis),
        patch("shared.security.user_sessions.delete_all_refresh_tokens_for_user") as refresh_del,
        patch("shared.security.namespace_rbac.DatabaseManager.database_exists", return_value=True),
        patch("shared.security.namespace_rbac.get_db_session", side_effect=fake_session),
        patch("shared.security.jwt.is_token_blacklisted", return_value=False),
        patch("shared.cache.rate_limit_deps._check_limit_sync", return_value=(True, 1, 1)),
    ):
        headers = {"Authorization": f"Bearer {make_token(sample_user.id)}"}
        client = TestClient(app)
        client.refresh_del = refresh_del
        yield client, headers, add_member, mock_redis


def _link(client, headers, user_id):
    return client.post(f"/api/v1/users/{user_id}/password-reset-link", headers=headers)


def _token(url):
    return url.rsplit("/", 1)[1]


def _redeem(client, token, pw=NEW_PW):
    return client.post("/api/v1/auth/password-reset", data={"token": token, "new_password": pw})


def test_manager_creates_link(env):
    client, headers, add_member, redis = env
    target = add_member("bob", {"plays": "r"})
    resp = _link(client, headers, target.id)

    assert resp.status_code == 200
    url = resp.json()["reset_url"]
    assert url.startswith("https://tauto.test/authentication/reset/")
    digest = hashlib.sha256(_token(url).encode()).hexdigest()
    redis.setex.assert_any_call(
        f"pwreset:{digest}", 86400, json.dumps({"user_id": target.id, "actor_id": 1})
    )
    redis.set.assert_any_call(f"pwreset:user:{target.id}", digest, ex=86400, get=True)


def test_non_manager_403(env, tenant_db, sample_user):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    role = tenant_db.query(Role).filter_by(name="manager").one()
    role.endpoints = {"namespace_users": "r", "plays": "rw"}
    tenant_db.commit()

    assert _link(client, headers, target.id).status_code == 403
    assert _link(client, headers, 99999).status_code == 403  # no existence oracle


def test_unknown_user_404_for_manager(env):
    client, headers, _, _ = env
    assert _link(client, headers, 99999).status_code == 404


def test_cannot_reset_higher_privileged_user_403(env):
    client, headers, add_member, _ = env
    boss = add_member("boss", {"namespace_users": "rw", "roles": "rwd"})
    resp = _link(client, headers, boss.id)
    assert resp.status_code == 403 and resp.json()["detail"] == "cannot_grant_target_roles"


def test_disabled_user_409(env, root_db):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    target.disabled_at = datetime.now(UTC)
    root_db.commit()
    resp = _link(client, headers, target.id)
    assert resp.status_code == 409 and resp.json()["detail"] == "user_disabled"


def test_reset_sets_password_and_ends_sessions(env, root_db, make_token, sample_user):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    root_db.add(UserTOTP(user_id=target.id, _secret_encrypted="", enabled=True))
    root_db.commit()
    old_jwt = make_token(target.id, target.token_version)

    url = _link(client, headers, target.id).json()["reset_url"]
    resp = _redeem(client, _token(url))

    assert resp.status_code == 200 and resp.json() == {"message": "Password updated"}
    root_db.refresh(target)
    from shared.security.passwords import verify_password

    assert verify_password(NEW_PW, target.password)
    assert target.token_version == 1
    assert root_db.query(UserTOTP).filter_by(user_id=target.id, enabled=True).count() == 1
    me = client.post(
        f"/api/v1/users/{target.id}/password-reset-link",
        headers={"Authorization": f"Bearer {old_jwt}"},
    )
    assert me.status_code == 401


def test_reset_token_single_use(env):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    token = _token(_link(client, headers, target.id).json()["reset_url"])

    assert _redeem(client, token).status_code == 200
    again = _redeem(client, token)
    assert again.status_code == 400 and again.json()["detail"] == "reset_link_invalid"
    assert _redeem(client, "never-issued").status_code == 400


def test_short_password_keeps_link_alive(env):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    token = _token(_link(client, headers, target.id).json()["reset_url"])

    assert _redeem(client, token, "short").status_code == 422
    assert _redeem(client, token).status_code == 200


def test_new_link_cancels_old(env):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    first = _token(_link(client, headers, target.id).json()["reset_url"])
    second = _token(_link(client, headers, target.id).json()["reset_url"])

    assert _redeem(client, first).status_code == 400
    assert _redeem(client, second).status_code == 200


def test_disabled_after_issue_not_reactivated(env, root_db):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    token = _token(_link(client, headers, target.id).json()["reset_url"])
    target.disabled_at = datetime.now(UTC)
    root_db.commit()

    assert _redeem(client, token).status_code == 400
    root_db.refresh(target)
    assert target.disabled_at is not None


@pytest.mark.cloud_only
def test_routes_absent_in_cloud():
    from unittest.mock import patch as p

    with (
        p("shared.observability.telemetry.init_telemetry"),
        p("shared.observability.telemetry.instrument_app"),
        p("shared.observability.telemetry.is_metrics_enabled", return_value=False),
    ):
        from root.app import create_app

        paths = create_app().openapi()["paths"]
    assert "/api/v1/auth/password-reset" not in paths
    assert "/api/v1/users/{user_id}/password-reset-link" not in paths


def test_self_reset_403(env, sample_user):
    client, headers, _, _ = env
    resp = _link(client, headers, sample_user.id)
    assert resp.status_code == 403 and resp.json()["detail"] == "cannot_reset_own_password"


def test_reset_revokes_api_tokens_refresh_tokens_and_audits(env, root_db):
    from root.models.AdminAuditEvent import AdminAuditEvent
    from shared.models.APIToken import APIToken
    from shared.models.Namespace import Namespace

    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    ns = root_db.query(Namespace).filter_by(name="default").one()
    tok = APIToken(user_id=target.id, namespace_id=ns.id, token_hash="h", name="t")
    root_db.add(tok)
    root_db.commit()

    token = _token(_link(client, headers, target.id).json()["reset_url"])
    assert _redeem(client, token).status_code == 200

    root_db.refresh(tok)
    assert tok.is_active is False
    client.refresh_del.assert_called_once_with(target.id)
    actions = {e.action: e for e in root_db.query(AdminAuditEvent).all()}
    assert actions["password_reset.link_created"].target_id == str(target.id)
    assert actions["password_reset.used"].target_id == str(target.id)


def test_interleaved_creates_leave_one_live_link(env, mock_redis):
    """Create B lands between A's key write and A's pointer swap."""
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    first = _token(_link(client, headers, target.id).json()["reset_url"])
    # Simulate the racing create: its key and pointer swap happened before ours finished.
    second = _token(_link(client, headers, target.id).json()["reset_url"])
    third = _token(_link(client, headers, target.id).json()["reset_url"])

    live = [k for k in mock_redis._store if k.startswith("pwreset:") and ":user:" not in k]
    assert len(live) == 1
    assert _redeem(client, first).status_code == 400
    assert _redeem(client, second).status_code == 400
    assert _redeem(client, third).status_code == 200


def test_a_create_landing_inside_anothers_pointer_swap_leaves_one_live_link(env, mock_redis):
    """B's whole create runs between A's key write and A's pointer swap."""
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    real_set = mock_redis.set
    inner = {}

    def racing_set(key, *args, **kwargs):
        if key == f"pwreset:user:{target.id}" and "racing" not in inner:
            inner["racing"] = True
            inner["b"] = _token(_link(client, headers, target.id).json()["reset_url"])
        return real_set(key, *args, **kwargs)

    mock_redis.set = racing_set  # type: ignore[method-assign]
    a = _token(_link(client, headers, target.id).json()["reset_url"])

    live = [k for k in mock_redis._store if k.startswith("pwreset:") and ":user:" not in k]
    assert len(live) == 1
    assert {_redeem(client, t).status_code for t in (a, inner["b"])} == {200, 400}


def test_consume_keeps_newer_pointer(env, mock_redis):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    token = _token(_link(client, headers, target.id).json()["reset_url"])
    # A newer link took over the pointer after our GETDEL would have run.
    mock_redis._store[f"pwreset:user:{target.id}"] = "newer-digest"
    assert _redeem(client, token).status_code == 200
    assert mock_redis._store[f"pwreset:user:{target.id}"] == "newer-digest"


def test_demoted_actor_link_revoked(env, tenant_db):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    token = _token(_link(client, headers, target.id).json()["reset_url"])
    tenant_db.query(Role).filter_by(name="manager").one().endpoints = {"plays": "rw"}
    tenant_db.commit()

    resp = _redeem(client, token)
    assert resp.status_code == 400 and resp.json()["detail"] == "reset_link_invalid"


def test_target_promoted_above_actor_revoked(env, tenant_db):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    token = _token(_link(client, headers, target.id).json()["reset_url"])
    tenant_db.query(Role).filter_by(name="r-bob").one().endpoints = {"roles": "rwd"}
    tenant_db.commit()

    assert _redeem(client, token).status_code == 400


def test_over_72_byte_password_422_link_survives(env):
    client, headers, add_member, _ = env
    target = add_member("bob", {"plays": "r"})
    token = _token(_link(client, headers, target.id).json()["reset_url"])

    assert _redeem(client, token, "a" * 73).status_code == 422
    assert _redeem(client, token).status_code == 200
