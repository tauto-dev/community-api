"""Webhook management routes and the public hook endpoints."""

import pytest

from tenant.models.Play import Play
from tenant.routes.v1 import hooks, webhooks
from tenant.services import inbound_webhooks

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"


@pytest.fixture
def client(route_client, tenant_db):
    tenant_db.add(Play(name="deploy"))
    tenant_db.flush()
    client = route_client(webhooks)
    client.app.include_router(webhooks.callback_router)
    return client


def test_create_shows_the_secret_once_and_the_url(client):
    body = {"name": "gh", "provider": "github", "play": "deploy", "branch": "main"}
    resp = client.post(f"/api/v1/webhooks{NS}", json=body)
    assert resp.status_code == 201, resp.text
    created = resp.json()["data"]
    assert len(created["secret"]) > 30
    assert "/hooks/v1/tenant-a/" in created["url"]

    listed = client.get(f"/api/v1/webhooks{NS}&play=deploy").json()["data"]
    assert [h["name"] for h in listed] == ["gh"]
    assert "secret" not in listed[0]

    rotated = client.post(f"/api/v1/webhooks/gh/rotate{NS}").json()["secret"]
    assert rotated != created["secret"]
    assert client.delete(f"/api/v1/webhooks/gh{NS}").status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "provider": "github"},
        {"name": "x", "provider": "github", "play": "deploy", "workflow": "w"},
        {"name": "x", "provider": "gitea", "play": "deploy"},
    ],
)
def test_a_webhook_needs_exactly_one_target_and_a_known_provider(client, body):
    assert client.post(f"/api/v1/webhooks{NS}", json=body).status_code == 422


def test_callback_key_is_shown_once_and_can_be_turned_off(client, tenant_db):
    resp = client.post(f"/api/v1/plays/deploy/callback{NS}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["url"].endswith("/hooks/v1/tenant-a/callback/deploy")
    play = tenant_db.query(Play).filter_by(name="deploy").one()
    assert play.host_config_key and resp.json()["host_config_key"] not in play.host_config_key
    assert client.delete(f"/api/v1/plays/deploy/callback{NS}").status_code == 200
    assert play.host_config_key == ""


def test_the_public_endpoint_caps_the_body(route_client):
    client = route_client(hooks)
    resp = client.post(
        "/hooks/v1/tenant-a/" + "h" * 32, content=b"x" * (inbound_webhooks.MAX_BODY_BYTES + 1)
    )
    assert resp.status_code == 413


def test_the_public_endpoint_hides_unknown_hooks(route_client):
    client = route_client(hooks)
    assert client.post("/hooks/v1/tenant-a/" + "z" * 32, content=b"{}").status_code == 404
    assert client.post("/hooks/v1/BAD..NS/" + "z" * 32, content=b"{}").status_code == 404
