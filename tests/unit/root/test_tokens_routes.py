import json
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.routes.v1.token_management import router as token_management_router
from root.routes.v1.tokens import hash_token
from root.routes.v1.tokens import router as tokens_router
from root.services.permissions_catalog import HIDDEN_PERMISSIONS
from shared.models.APIToken import APIToken
from shared.models.Namespace import Namespace
from shared.security.auth import configure_auth, get_root_db_session

pytestmark = pytest.mark.unit


def _build_tokens_client(root_db, secret_key):
    configure_auth(secret_key, "test-internal-secret")

    app = FastAPI()
    app.include_router(tokens_router)
    app.include_router(token_management_router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    return TestClient(app)


@pytest.fixture
def tokens_client(root_db, secret_key):
    with _build_tokens_client(root_db, secret_key) as client:
        yield client


def _create_namespace(root_db, user, name="teamone"):
    namespace = Namespace(name=name, createdBy=user.name)
    root_db.add(namespace)
    user.namespaces.append(namespace)
    root_db.commit()
    root_db.refresh(namespace)
    root_db.refresh(user)
    return namespace


def _create_token_record(root_db, user, namespace, name="deploy-token"):
    permissions = {
        "projects": ["read", "write"],
        **{perm: ["read", "write", "delete"] for perm in HIDDEN_PERMISSIONS},
    }
    token = APIToken(
        user_id=user.id,
        namespace_id=namespace.id,
        name=name,
        token_hash=hash_token(f"tauto_{name}"),
        token_last_chars="abcd1234",
        description="token description",
        permissions=permissions,
        is_active=True,
    )
    root_db.add(token)
    root_db.commit()
    root_db.refresh(token)
    return token


def test_create_token_returns_plaintext_token(tokens_client, root_db, sample_user, auth_headers):
    namespace = _create_namespace(root_db, sample_user, name="teamone")

    with patch(
        "root.services.api_token_issue.get_namespace_token_permissions",
        return_value={"projects": ["read", "write"], "hosts": ["read"]},
    ):
        response = tokens_client.post(
            "/api/v1/tokens",
            headers=auth_headers,
            data={
                "name": "deploy-token",
                "namespace_id": str(namespace.id),
                "permissions": json.dumps({"projects": ["read", "write"]}),
                "description": "created in test",
                "expires_in_days": "30",
            },
        )

    payload = response.json()
    created = root_db.query(APIToken).filter_by(name="deploy-token").first()

    assert response.status_code == 201
    assert payload["name"] == "deploy-token"
    assert payload["namespace_id"] == namespace.id
    assert payload["namespace_name"] == namespace.name
    assert payload["permissions"] == {"projects": ["read", "write"]}
    assert payload["token"].startswith("tauto_")
    assert len(payload["token_last_chars"]) == 8
    assert created is not None


def test_create_token_rejects_action_not_held_in_selected_namespace(
    tokens_client, root_db, sample_user, auth_headers
):
    namespace = _create_namespace(root_db, sample_user, name="teamone")

    with patch(
        "root.services.api_token_issue.get_namespace_token_permissions",
        return_value={"projects": ["read"]},
    ):
        response = tokens_client.post(
            "/api/v1/tokens",
            headers=auth_headers,
            data={
                "name": "escalated-token",
                "namespace_id": str(namespace.id),
                "permissions": json.dumps({"projects": ["read", "write"]}),
            },
        )

    assert response.status_code == 403
    assert "projects:write" in response.json()["detail"]
    assert root_db.query(APIToken).filter_by(name="escalated-token").first() is None


def test_create_token_does_not_add_hidden_full_access(
    tokens_client, root_db, sample_user, auth_headers
):
    namespace = _create_namespace(root_db, sample_user, name="teamone")

    with patch(
        "root.services.api_token_issue.get_namespace_token_permissions",
        return_value={"projects": ["read"]},
    ):
        response = tokens_client.post(
            "/api/v1/tokens",
            headers=auth_headers,
            data={
                "name": "least-privilege-token",
                "namespace_id": str(namespace.id),
                "permissions": json.dumps({"projects": ["read"]}),
            },
        )

    created = root_db.query(APIToken).filter_by(name="least-privilege-token").one()
    assert response.status_code == 201
    assert created.permissions == {"projects": ["read"]}


def test_create_token_rejects_user_with_no_role_permissions(
    tokens_client, root_db, sample_user, auth_headers
):
    namespace = _create_namespace(root_db, sample_user, name="teamone")

    with patch("root.services.api_token_issue.get_namespace_token_permissions", return_value={}):
        response = tokens_client.post(
            "/api/v1/tokens",
            headers=auth_headers,
            data={
                "name": "unscoped-token",
                "namespace_id": str(namespace.id),
                "permissions": json.dumps({"projects": ["read"]}),
            },
        )

    assert response.status_code == 403
    assert root_db.query(APIToken).filter_by(name="unscoped-token").first() is None


def test_create_token_rejects_hidden_permissions(tokens_client, root_db, sample_user, auth_headers):
    namespace = _create_namespace(root_db, sample_user, name="teamone")

    with patch(
        "root.services.api_token_issue.get_namespace_token_permissions",
        return_value={"namespace": ["read"]},
    ):
        response = tokens_client.post(
            "/api/v1/tokens",
            headers=auth_headers,
            data={
                "name": "hidden-token",
                "namespace_id": str(namespace.id),
                "permissions": json.dumps({"namespace": ["read"]}),
            },
        )

    assert response.status_code == 403
    assert "namespace:read" in response.json()["detail"]


def test_create_token_rejects_empty_effective_permissions(
    tokens_client, root_db, sample_user, auth_headers
):
    namespace = _create_namespace(root_db, sample_user, name="teamone")

    with patch(
        "root.services.api_token_issue.get_namespace_token_permissions",
        return_value={"projects": ["read"]},
    ):
        response = tokens_client.post(
            "/api/v1/tokens",
            headers=auth_headers,
            data={
                "name": "empty-token",
                "namespace_id": str(namespace.id),
                "permissions": json.dumps({"projects": []}),
            },
        )

    assert response.status_code == 400
    assert "at least one" in response.json()["detail"]


def test_permissions_are_scoped_to_selected_namespace(
    tokens_client, root_db, sample_user, auth_headers
):
    namespace = _create_namespace(root_db, sample_user, name="teamone")

    with patch(
        "root.routes.v1.tokens.get_namespace_token_permissions",
        return_value={"projects": ["read"], "hosts": ["read", "write"]},
    ) as get_permissions:
        response = tokens_client.get(
            f"/api/v1/tokens/permissions?namespace_id={namespace.id}",
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.json() == {"permissions": {"projects": ["read"], "hosts": ["read", "write"]}}
    get_permissions.assert_called_once()
    assert get_permissions.call_args.args[1].id == namespace.id


def test_permissions_endpoint_hides_non_member_namespace(
    tokens_client, root_db, sample_user, auth_headers
):
    namespace = Namespace(name="other-team", createdBy="other-user")
    root_db.add(namespace)
    root_db.commit()

    response = tokens_client.get(
        f"/api/v1/tokens/permissions?namespace_id={namespace.id}",
        headers=auth_headers,
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Namespace not found or access denied"


def test_list_tokens_returns_current_user_tokens(tokens_client, root_db, sample_user, auth_headers):
    namespace = _create_namespace(root_db, sample_user, name="teamone")
    _create_token_record(root_db, sample_user, namespace)

    response = tokens_client.get("/api/v1/tokens", headers=auth_headers)

    payload = response.json()
    assert response.status_code == 200
    assert payload["meta"] == {"total_count": 1, "page": 1, "page_size": 10}
    assert len(payload["data"]) == 1
    assert payload["data"][0]["name"] == "deploy-token"
    assert payload["data"][0]["permissions"] == {"projects": ["read", "write"]}


def test_get_token_returns_token_details(tokens_client, root_db, sample_user, auth_headers):
    namespace = _create_namespace(root_db, sample_user, name="teamone")
    token = _create_token_record(root_db, sample_user, namespace)

    response = tokens_client.get(f"/api/v1/tokens/{token.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["data"]["id"] == token.id
    assert response.json()["data"]["permissions"] == {"projects": ["read", "write"]}


def test_update_token_updates_mutable_fields(tokens_client, root_db, sample_user, auth_headers):
    namespace = _create_namespace(root_db, sample_user, name="teamone")
    token = _create_token_record(root_db, sample_user, namespace)

    with patch(
        "root.routes.v1.token_management.get_namespace_token_permissions",
        return_value={"projects": ["read"], "hosts": ["read"]},
    ):
        response = tokens_client.put(
            f"/api/v1/tokens/{token.id}",
            headers=auth_headers,
            data={
                "name": "updated-token",
                "description": "updated description",
                "permissions": json.dumps({"hosts": ["read"]}),
                "is_active": "false",
            },
        )

    root_db.refresh(token)

    assert response.status_code == 200
    assert response.json() == {"message": "Token updated successfully"}
    assert token.name == "updated-token"
    assert token.description == "updated description"
    assert token.is_active is False
    assert token.permissions["hosts"] == ["read"]
    assert all(
        hidden_permission not in token.permissions for hidden_permission in HIDDEN_PERMISSIONS
    )


def test_update_token_rejects_permission_no_longer_held(
    tokens_client, root_db, sample_user, auth_headers
):
    namespace = _create_namespace(root_db, sample_user, name="teamone")
    token = _create_token_record(root_db, sample_user, namespace)

    with patch(
        "root.routes.v1.token_management.get_namespace_token_permissions",
        return_value={"projects": ["read"]},
    ):
        response = tokens_client.put(
            f"/api/v1/tokens/{token.id}",
            headers=auth_headers,
            data={"permissions": json.dumps({"projects": ["read", "write"]})},
        )

    root_db.refresh(token)
    assert response.status_code == 403
    assert "projects:write" in response.json()["detail"]
    assert token.permissions["projects"] == ["read", "write"]


def test_update_token_replaces_legacy_hidden_permissions(
    tokens_client, root_db, sample_user, auth_headers
):
    namespace = _create_namespace(root_db, sample_user, name="teamone")
    token = _create_token_record(root_db, sample_user, namespace)

    with patch(
        "root.routes.v1.token_management.get_namespace_token_permissions",
        return_value={"projects": ["read"]},
    ):
        response = tokens_client.put(
            f"/api/v1/tokens/{token.id}",
            headers=auth_headers,
            data={"permissions": json.dumps({"projects": ["read"]})},
        )

    root_db.refresh(token)
    assert response.status_code == 200
    assert token.permissions == {"projects": ["read"]}


def test_update_token_rejects_empty_effective_permissions(
    tokens_client, root_db, sample_user, auth_headers
):
    namespace = _create_namespace(root_db, sample_user, name="teamone")
    token = _create_token_record(root_db, sample_user, namespace)

    with patch(
        "root.routes.v1.token_management.get_namespace_token_permissions",
        return_value={"projects": ["read"]},
    ):
        response = tokens_client.put(
            f"/api/v1/tokens/{token.id}",
            headers=auth_headers,
            data={"permissions": json.dumps({"projects": []})},
        )

    root_db.refresh(token)
    assert response.status_code == 400
    assert "at least one" in response.json()["detail"]
    assert token.permissions["projects"] == ["read", "write"]


def test_delete_token_revokes_token(tokens_client, root_db, sample_user, auth_headers):
    namespace = _create_namespace(root_db, sample_user, name="teamone")
    token = _create_token_record(root_db, sample_user, namespace)

    response = tokens_client.delete(f"/api/v1/tokens/{token.id}", headers=auth_headers)

    deleted = root_db.query(APIToken).filter_by(id=token.id).first()
    assert response.status_code == 200
    assert response.json() == {"message": "Token revoked successfully"}
    assert deleted is None


@pytest.mark.parametrize(("sent", "expires"), [({}, True), ({"expires_in_days": "0"}, False)])
def test_expiry_defaults_to_90_days_and_0_means_never(
    tokens_client, root_db, sample_user, auth_headers, sent, expires
):
    namespace = _create_namespace(root_db, sample_user, name="teamone")
    with patch(
        "root.services.api_token_issue.get_namespace_token_permissions",
        return_value={"projects": ["read"]},
    ):
        response = tokens_client.post(
            "/api/v1/tokens",
            headers=auth_headers,
            data={
                "name": "t",
                "namespace_id": str(namespace.id),
                "permissions": json.dumps({"projects": ["read"]}),
                **sent,
            },
        )

    assert response.status_code == 201, response.text
    created = root_db.query(APIToken).filter_by(name="t").first()
    if expires:
        days = (created.expires_at.replace(tzinfo=UTC) - datetime.now(UTC)).days
        assert 89 <= days <= 90
    else:
        assert created.expires_at is None
