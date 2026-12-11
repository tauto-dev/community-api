from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.routes.v1.user_account_deletion import router as user_account_deletion_router
from root.routes.v1.users import router as users_router
from shared.models.Namespace import Namespace
from shared.models.User import User
from shared.security.auth import configure_auth, get_root_db_session

pytestmark = pytest.mark.unit


def _build_users_client(root_db, secret_key):
    configure_auth(secret_key, "test-internal-secret")

    app = FastAPI()
    app.include_router(users_router)
    app.include_router(user_account_deletion_router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    return TestClient(app)


@pytest.fixture
def users_client(root_db, secret_key):
    with _build_users_client(root_db, secret_key) as client:
        yield client


def _attach_namespace(root_db, user, name="teamone"):
    namespace = Namespace(name=name, createdBy=user.name)
    root_db.add(namespace)
    user.namespaces.append(namespace)
    root_db.commit()
    root_db.refresh(namespace)
    root_db.refresh(user)
    return namespace


# ── GET /me ─────────────────────────────────────────────────────────────────


def test_get_me_returns_current_user_profile(users_client, root_db, sample_user, auth_headers):
    _attach_namespace(root_db, sample_user, name="teamone")

    response = users_client.get("/api/v1/users/me", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {
        "data": {
            "id": sample_user.id,
            "name": sample_user.name,
            "email": sample_user.email,
            "namespaces": ["teamone"],
            "has_local_password": True,
            "ui_preferences": {},
        }
    }


def test_get_me_returns_empty_namespaces_when_user_has_none(
    users_client, sample_user, auth_headers
):
    response = users_client.get("/api/v1/users/me", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["data"]["namespaces"] == []


def test_get_me_rejects_unauthenticated_request(users_client):
    response = users_client.get("/api/v1/users/me")

    assert response.status_code == 401


# ── PUT /me/preferences/table-columns ────────────────────────────────────────

_COLUMNS_URL = "/api/v1/users/me/preferences/table-columns"


def test_put_table_columns_persists_selection(users_client, root_db, sample_user, auth_headers):
    response = users_client.put(
        f"{_COLUMNS_URL}/hosts",
        headers=auth_headers,
        json={"columns": ["name", "ip"]},
    )

    assert response.status_code == 200
    assert response.json()["data"]["ui_preferences"] == {"tableColumns": {"hosts": ["name", "ip"]}}

    root_db.refresh(sample_user)
    assert sample_user.ui_preferences == {"tableColumns": {"hosts": ["name", "ip"]}}


def test_put_table_columns_keeps_other_resources(users_client, root_db, sample_user, auth_headers):
    users_client.put(
        f"{_COLUMNS_URL}/hosts", headers=auth_headers, json={"columns": ["name", "ip"]}
    )
    response = users_client.put(
        f"{_COLUMNS_URL}/runs", headers=auth_headers, json={"columns": ["name", "status"]}
    )

    assert response.status_code == 200
    assert response.json()["data"]["ui_preferences"]["tableColumns"] == {
        "hosts": ["name", "ip"],
        "runs": ["name", "status"],
    }


def test_put_table_columns_overwrites_same_resource(users_client, sample_user, auth_headers):
    users_client.put(
        f"{_COLUMNS_URL}/hosts", headers=auth_headers, json={"columns": ["name", "ip"]}
    )
    response = users_client.put(
        f"{_COLUMNS_URL}/hosts", headers=auth_headers, json={"columns": ["name"]}
    )

    assert response.json()["data"]["ui_preferences"]["tableColumns"]["hosts"] == ["name"]


def test_put_table_columns_rejects_unknown_resource(users_client, sample_user, auth_headers):
    response = users_client.put(
        f"{_COLUMNS_URL}/not-a-resource",
        headers=auth_headers,
        json={"columns": ["name"]},
    )

    assert response.status_code == 400


def test_put_table_columns_rejects_empty_selection(users_client, sample_user, auth_headers):
    response = users_client.put(f"{_COLUMNS_URL}/hosts", headers=auth_headers, json={"columns": []})

    assert response.status_code == 422


def test_put_table_columns_rejects_oversized_selection(users_client, sample_user, auth_headers):
    response = users_client.put(
        f"{_COLUMNS_URL}/hosts",
        headers=auth_headers,
        json={"columns": [f"col{i}" for i in range(41)]},
    )

    assert response.status_code == 422


def test_put_table_columns_rejects_overlong_column_name(users_client, sample_user, auth_headers):
    response = users_client.put(
        f"{_COLUMNS_URL}/hosts",
        headers=auth_headers,
        json={"columns": ["x" * 65]},
    )

    assert response.status_code == 422


def test_put_table_columns_rejects_unauthenticated_request(users_client):
    response = users_client.put(f"{_COLUMNS_URL}/hosts", json={"columns": ["name"]})

    assert response.status_code == 401


# ── PATCH /me ────────────────────────────────────────────────────────────────


def test_patch_me_updates_name(users_client, root_db, sample_user, auth_headers):
    response = users_client.patch(
        "/api/v1/users/me",
        headers=auth_headers,
        data={"name": "updated-user"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["name"] == "updated-user"
    root_db.refresh(sample_user)
    assert sample_user.name == "updated-user"


def test_patch_me_rejects_taken_name(users_client, root_db, sample_user, auth_headers):
    other = User(name="other-user", email="other@example.com", password=None, email_verified=True)
    root_db.add(other)
    root_db.commit()

    response = users_client.patch(
        "/api/v1/users/me",
        headers=auth_headers,
        data={"name": "other-user"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Name already taken"


def test_patch_me_rejects_no_fields(users_client, sample_user, auth_headers):
    response = users_client.patch("/api/v1/users/me", headers=auth_headers, data={})

    assert response.status_code == 400
    assert response.json()["detail"] == "No fields provided to update"


def test_patch_me_rejects_name_too_short(users_client, sample_user, auth_headers):
    response = users_client.patch(
        "/api/v1/users/me",
        headers=auth_headers,
        data={"name": "x"},
    )

    assert response.status_code == 400
    assert "2 and 64" in response.json()["detail"]


def test_patch_me_rejects_unauthenticated_request(users_client):
    response = users_client.patch("/api/v1/users/me", data={"name": "hacker"})

    assert response.status_code == 401


# ── DELETE /me ───────────────────────────────────────────────────────────────


@pytest.mark.cloud_only
def test_delete_me_removes_own_account(users_client, root_db, sample_user, auth_headers):
    @contextmanager
    def _mock_session_scope(ns_name):
        mock_session = MagicMock()
        mock_session.query.return_value.filter_by.return_value.first.return_value = None
        yield mock_session

    with (
        patch("root.services.account_deletion.session_scope", _mock_session_scope),
        patch("root.services.account_deletion.NamespaceCache.invalidate_user"),
        patch("root.services.account_deletion.invalidate_otp"),
    ):
        response = users_client.delete("/api/v1/users/me", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {"message": "Account deleted successfully"}
    assert root_db.query(User).filter_by(id=sample_user.id).first() is None


# ── DELETE /me: succession ───────────────────────────────────────────────────
#
# Deleting an account is a right and is never blocked. Where it would leave a
# workspace with nobody able to manage roles, administration is handed to
# another member instead.


@contextmanager
def _delete_me_patches(successor=None, lock_acquired=True):
    @contextmanager
    def _mock_session_scope(_ns_name):
        session = MagicMock()
        session.query.return_value.filter_by.return_value.first.return_value = None
        yield session

    @contextmanager
    def _fake_lock(_database, _key):
        yield lock_acquired

    with (
        patch("root.services.account_deletion.session_scope", _mock_session_scope),
        patch("root.services.account_deletion.NamespaceCache.invalidate_user"),
        patch("root.services.account_deletion.invalidate_otp"),
        patch("root.services.account_deletion.Namespace.orphan_if_empty"),
        patch("root.services.account_deletion.try_advisory_lock", side_effect=_fake_lock),
        patch(
            "root.services.account_deletion.transfer_administration_if_needed",
            return_value=successor,
        ) as transfer,
        patch(
            "root.services.account_deletion.send_namespace_administration_transferred_email"
        ) as send_email,
    ):
        yield transfer, send_email


def _namespace_with_colleague(root_db, sample_user, name="teamone"):
    namespace = Namespace(name=name, createdBy=sample_user.name)
    root_db.add(namespace)
    sample_user.namespaces.append(namespace)
    colleague = User(name="colleague", email="colleague@example.com", password=None)
    root_db.add(colleague)
    colleague.namespaces.append(namespace)
    root_db.commit()
    return namespace, colleague


@pytest.mark.cloud_only
def test_delete_me_transfers_administration_and_notifies_the_successor(
    users_client, root_db, sample_user, auth_headers
):
    _, colleague = _namespace_with_colleague(root_db, sample_user)

    with _delete_me_patches(successor=colleague.name) as (transfer, send_email):
        response = users_client.delete("/api/v1/users/me", headers=auth_headers)

    assert response.status_code == 200
    assert root_db.query(User).filter_by(id=sample_user.id).first() is None

    # Run before the departing member's row is deleted, so the holder count
    # still includes them and the check matches the leave path.
    transfer.assert_called_once()
    assert transfer.call_args.args[1] == sample_user.name

    send_email.assert_called_once()
    assert send_email.call_args.kwargs["to"] == colleague.email
    assert send_email.call_args.kwargs["namespace"] == "teamone"
    assert send_email.call_args.kwargs["previous_admin"] == sample_user.name


@pytest.mark.cloud_only
def test_delete_me_sends_no_notice_when_no_transfer_was_needed(
    users_client, root_db, sample_user, auth_headers
):
    _namespace_with_colleague(root_db, sample_user)

    with _delete_me_patches(successor=None) as (_, send_email):
        response = users_client.delete("/api/v1/users/me", headers=auth_headers)

    assert response.status_code == 200
    send_email.assert_not_called()


@pytest.mark.cloud_only
def test_delete_me_is_never_blocked_by_a_failing_succession(
    users_client, root_db, sample_user, auth_headers
):
    """An irreversible deletion must not be unwound over a role insert."""
    _namespace_with_colleague(root_db, sample_user)

    with _delete_me_patches() as (transfer, send_email):
        transfer.side_effect = RuntimeError("tenant database unreachable")
        response = users_client.delete("/api/v1/users/me", headers=auth_headers)

    assert response.status_code == 200
    assert root_db.query(User).filter_by(id=sample_user.id).first() is None
    send_email.assert_not_called()


@pytest.mark.cloud_only
def test_delete_me_proceeds_when_the_membership_lock_is_unavailable(
    users_client, root_db, sample_user, auth_headers
):
    """Deletion is a right — it is not blocked on a lock, only succession is."""
    _namespace_with_colleague(root_db, sample_user)

    with _delete_me_patches(successor="colleague", lock_acquired=False) as (transfer, send_email):
        response = users_client.delete("/api/v1/users/me", headers=auth_headers)

    assert response.status_code == 200
    assert root_db.query(User).filter_by(id=sample_user.id).first() is None
    transfer.assert_not_called()
    send_email.assert_not_called()


@pytest.mark.cloud_only
def test_delete_me_survives_an_unresolvable_successor_address(
    users_client, root_db, sample_user, auth_headers
):
    _namespace_with_colleague(root_db, sample_user)

    with _delete_me_patches(successor="ghost-who-is-not-a-root-user") as (_, send_email):
        response = users_client.delete("/api/v1/users/me", headers=auth_headers)

    assert response.status_code == 200
    send_email.assert_not_called()


# ── PUT /me/preferences/accent ──────────────────────────────────────────────

_ACCENT_URL = "/api/v1/users/me/preferences/accent"


def test_put_accent_persists_choice(users_client, root_db, sample_user, auth_headers):
    response = users_client.put(_ACCENT_URL, headers=auth_headers, json={"accent": "ultraviolet"})

    assert response.status_code == 200
    assert response.json()["data"]["ui_preferences"] == {"accentTheme": "ultraviolet"}
    root_db.refresh(sample_user)
    assert sample_user.ui_preferences == {"accentTheme": "ultraviolet"}


def test_put_accent_keeps_other_preferences(users_client, sample_user, auth_headers):
    users_client.put(
        f"{_COLUMNS_URL}/hosts", headers=auth_headers, json={"columns": ["name", "ip"]}
    )
    users_client.put(_ACCENT_URL, headers=auth_headers, json={"accent": "ultraviolet"})
    response = users_client.put(_ACCENT_URL, headers=auth_headers, json={"accent": "ocean"})

    assert response.json()["data"]["ui_preferences"] == {
        "tableColumns": {"hosts": ["name", "ip"]},
        "accentTheme": "ocean",
    }


@pytest.mark.parametrize("body", [{"accent": "blue"}, {"accent": ""}, {}])
def test_put_accent_rejects_unknown_theme(users_client, sample_user, auth_headers, body):
    response = users_client.put(_ACCENT_URL, headers=auth_headers, json=body)

    assert response.status_code == 422


def test_put_accent_rejects_unauthenticated_request(users_client):
    response = users_client.put(_ACCENT_URL, json={"accent": "ultraviolet"})

    assert response.status_code == 401


# ── PUT /me/preferences/resource-view ───────────────────────────────────────

_RESOURCE_VIEW_URL = "/api/v1/users/me/preferences/resource-view"


def test_put_resource_view_persists_and_keeps_other_preferences(
    users_client, root_db, sample_user, auth_headers
):
    users_client.put(_ACCENT_URL, headers=auth_headers, json={"accent": "ultraviolet"})
    response = users_client.put(_RESOURCE_VIEW_URL, headers=auth_headers, json={"view": "visual"})

    assert response.status_code == 200
    assert response.json()["data"]["ui_preferences"] == {
        "accentTheme": "ultraviolet",
        "resourceView": "visual",
    }


@pytest.mark.parametrize("body", [{"view": "table"}, {"view": ""}, {}])
def test_put_resource_view_rejects_unknown_view(users_client, sample_user, auth_headers, body):
    response = users_client.put(_RESOURCE_VIEW_URL, headers=auth_headers, json=body)

    assert response.status_code == 422


def test_put_resource_view_rejects_unauthenticated_request(users_client):
    assert users_client.put(_RESOURCE_VIEW_URL, json={"view": "form"}).status_code == 401


# ── PUT /me/preferences/notifications ───────────────────────────────────────

_NOTIFICATIONS_URL = "/api/v1/users/me/preferences/notifications"


def test_put_notifications_stores_the_outcomes_and_keeps_other_preferences(
    users_client, root_db, sample_user, auth_headers
):
    users_client.put(_ACCENT_URL, headers=auth_headers, json={"accent": "ultraviolet"})
    response = users_client.put(
        _NOTIFICATIONS_URL,
        headers=auth_headers,
        json={"run_outcomes": ["failed", "cancelled", "failed"]},
    )

    assert response.status_code == 200
    assert response.json()["data"]["ui_preferences"] == {
        "accentTheme": "ultraviolet",
        "notifyMyRuns": ["cancelled", "failed"],
    }


def test_put_notifications_refuses_an_unknown_outcome(users_client, sample_user, auth_headers):
    response = users_client.put(
        _NOTIFICATIONS_URL, headers=auth_headers, json={"run_outcomes": ["exploded"]}
    )

    assert response.status_code == 422
