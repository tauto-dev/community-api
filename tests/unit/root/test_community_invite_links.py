"""Community invite links: the create/list URL and the public preview route."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from root.dependencies import get_root_db
from root.models.Invitation import Invitation
from root.routes.v1 import invitation_admin, invitations
from root.routes.v1.invitation_preview import router as preview_router
from shared.models.NamespaceUser import NamespaceUser
from shared.models.Role import Role
from shared.security.auth import configure_auth, get_root_db_session

pytestmark = pytest.mark.unit


def _app(root_db, *, preview: bool) -> FastAPI:
    app = FastAPI()
    app.include_router(invitations.router)
    app.include_router(invitation_admin.router)
    if preview:
        app.include_router(preview_router)
    app.dependency_overrides[get_root_db] = lambda: root_db
    app.dependency_overrides[get_root_db_session] = lambda: root_db
    return app


@pytest.fixture
def api(root_db, tenant_db, make_token, secret_key, sample_user, sample_namespace):
    """Returns (client, headers, set_access); the caller is a member with `access` on namespace_users."""
    role = Role(name="r", endpoints={"namespace_users": "rw"})
    tenant_db.add(role)
    tenant_db.add(NamespaceUser(name=sample_user.name, user_id=sample_user.id, roles=[role]))
    tenant_db.commit()

    def set_access(flag: str):
        role.endpoints = {"namespace_users": flag}
        tenant_db.commit()

    @contextmanager
    def fake_scope(_name):
        yield tenant_db

    configure_auth(secret_key, "test-internal-secret")
    client = TestClient(_app(root_db, preview=True))
    headers = {"Authorization": f"Bearer {make_token(sample_user.id)}"}
    with (
        patch("root.routes.v1.invitations.session_scope", side_effect=fake_scope),
        patch("root.routes.v1.invitation_admin.session_scope", side_effect=fake_scope),
        patch("shared.security.jwt.is_token_blacklisted", return_value=False),
        patch("shared.cache.rate_limit_deps._check_limit_sync", return_value=(True, 1, 1)),
    ):
        yield client, headers, set_access


def _add(root_db, ns, token="tok", *, used=False, hours=24):
    inv = Invitation(
        token=token,
        invited_name="bob",
        namespace_name=ns.name,
        expires_at=datetime.now(UTC) + timedelta(hours=hours),
        used=used,
    )
    root_db.add(inv)
    root_db.commit()
    return inv


def _create(client, headers, ns):
    return client.post(
        "/api/v1/invitations",
        data={"namespace": ns.name, "invited_name": "bob"},
        headers=headers,
    )


def _list(client, headers, ns):
    return client.get(f"/api/v1/invitations/{ns.name}", headers=headers).json()["data"]


def test_create_returns_invite_url(community, api, sample_namespace):
    client, headers, _ = api
    body = _create(client, headers, sample_namespace).json()

    assert body["invite_url"] == f"https://tauto.test/authentication/invite/{body['token']}"


def test_namespace_list_shows_url_to_managers_only(community, api, root_db, sample_namespace):
    client, headers, set_access = api
    _add(root_db, sample_namespace)

    assert _list(client, headers, sample_namespace)[0]["invite_url"] == (
        "https://tauto.test/authentication/invite/tok"
    )
    set_access("r")
    assert _list(client, headers, sample_namespace)[0].get("invite_url") is None


def test_used_invite_has_no_url(community, api, root_db, sample_namespace):
    client, headers, _ = api
    _add(root_db, sample_namespace, "used", used=True)
    _add(root_db, sample_namespace, "old", hours=-1)

    assert [i.get("invite_url") for i in _list(client, headers, sample_namespace)] == [None, None]


def test_preview_valid_token(community, api, root_db, sample_namespace):
    client, _, _ = api
    inv = _add(root_db, sample_namespace)
    expires = inv.expires_at.replace(tzinfo=UTC).isoformat()  # SQLite drops the offset

    response = client.post("/api/v1/invitations/preview", json={"token": "tok"})

    assert response.status_code == 200
    assert response.json() == {"invited_name": "bob", "expires_at": expires}


@pytest.mark.parametrize("kind", ["unknown", "used", "expired"])
def test_preview_expired_404(community, api, root_db, sample_namespace, kind):
    client, _, _ = api
    _add(
        root_db, sample_namespace, "tok", used=kind == "used", hours=-1 if kind == "expired" else 24
    )

    response = client.post(
        "/api/v1/invitations/preview", json={"token": "nope" if kind == "unknown" else "tok"}
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "invitation_invalid"


def test_cloud_has_no_invite_url_and_no_preview_route(monkeypatch, api, root_db, sample_namespace):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    client, headers, _ = api
    assert "invite_url" not in _create(client, headers, sample_namespace).json()

    _add(root_db, sample_namespace)
    assert "invite_url" not in _list(client, headers, sample_namespace)[0]

    from shared.env import is_community

    assert not is_community()
    with (
        patch("shared.observability.telemetry.init_telemetry"),
        patch("shared.observability.telemetry.instrument_app"),
        patch("shared.observability.telemetry.is_metrics_enabled", return_value=False),
    ):
        from root.app import create_app

        spec = create_app().openapi()
    paths = spec["paths"]
    schemas = spec["components"]["schemas"]
    for name in ("InvitationCreatedResponse", "InvitationListItem"):
        assert "invite_url" not in schemas[name]["required"]
    assert "/api/v1/invitations/preview/{token}" not in paths
