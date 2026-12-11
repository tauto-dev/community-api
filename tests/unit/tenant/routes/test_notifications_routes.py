"""Notification target routes: secrets are stored encrypted and never returned."""

import httpx
import pytest

from tenant.models.NotificationTarget import NotificationTarget
from tenant.models.Play import Play
from tenant.routes.v1 import notifications

pytestmark = pytest.mark.unit

URL = "/api/v1/notifications?namespace=tenant-a"


@pytest.fixture
def client(route_client, tenant_db, monkeypatch):
    tenant_db.add(Play(name="deploy"))
    tenant_db.flush()
    # The per-namespace cap lives in Redis: never let a unit test depend on it.
    monkeypatch.setattr(notifications, "_test_allowed", lambda _ns: True)
    return route_client(notifications)


def test_webhook_secrets_are_encrypted_and_hidden(client, tenant_db):
    resp = client.post(
        URL,
        json={
            "name": "ops",
            "type": "webhook",
            "url": "https://hooks.example.com/abc?token=t0p",
            "secret": "s3cret",
            "events": ["failed", "succeeded"],
            "plays": ["deploy"],
        },
    )

    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    assert data["url_host"] == "hooks.example.com" and data["has_secret"] is True
    assert "t0p" not in resp.text and "s3cret" not in resp.text
    row = tenant_db.query(NotificationTarget).filter_by(name="ops").one()
    assert "t0p" not in row.url and row.secret != "s3cret"
    assert [p.name for p in row.plays] == ["deploy"]


def test_update_without_url_keeps_the_saved_one(client, tenant_db):
    body = {"name": "ops", "type": "webhook", "url": "https://hooks.example.com/abc"}
    client.post(URL, json=body)
    saved = tenant_db.query(NotificationTarget).filter_by(name="ops").one().url

    resp = client.post(
        "/api/v1/notifications/ops?namespace=tenant-a",
        json={"name": "ops", "type": "webhook", "events": ["cancelled"]},
    )

    assert resp.status_code == 200, resp.text
    tenant_db.expire_all()
    row = tenant_db.query(NotificationTarget).filter_by(name="ops").one()
    assert (row.url, row.events) == (saved, "cancelled")


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"name": "x", "type": "webhook"}, 422),  # no URL
        ({"name": "x", "type": "email"}, 422),  # no recipient
        ({"name": "x", "type": "email", "emails": ["not-an-email"]}, 422),
        ({"name": "x", "type": "sms", "url": "https://a.example.com"}, 422),
        ({"name": "x", "type": "webhook", "url": "https://a.example.com", "events": []}, 422),
        ({"name": "x", "type": "webhook", "url": "https://a.example.com", "plays": ["nope"]}, 404),
    ],
)
def test_invalid_targets_are_rejected(client, body, code):
    assert client.post(URL, json=body).status_code == code


def test_private_urls_are_refused_outside_development(client, monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_ENV", "production")

    resp = client.post(URL, json={"name": "x", "type": "webhook", "url": "http://10.0.0.5/hook"})

    assert resp.status_code == 400
    assert "non-public" in resp.json()["detail"]


def test_test_endpoint_reports_delivery_failure(client, monkeypatch):
    client.post(URL, json={"name": "ops", "type": "webhook", "url": "https://hooks.example.com/a"})

    def refuse(target, secrets, event):
        assert event["test"] is True and secrets[0] == "https://hooks.example.com/a"
        request = httpx.Request("POST", "https://hooks.example.com/a?token=t0p-secret")
        raise httpx.HTTPStatusError(
            "Client error '410 Gone' for url 'https://hooks.example.com/a?token=t0p-secret'",
            request=request,
            response=httpx.Response(410, request=request),
        )

    monkeypatch.setattr(notifications.run_notifications, "deliver", refuse)

    resp = client.post("/api/v1/notifications/ops/test?namespace=tenant-a")

    assert resp.status_code == 502
    assert resp.json()["detail"] == "Delivery failed: HTTP 410"
    assert "t0p-secret" not in resp.text  # httpx messages embed the (secret) URL
    # The outcome stays visible on the target, not only in the logs.
    [listed] = client.get(URL).json()["data"]
    assert listed["last_status"] == "failed"
    assert listed["last_error"] == "HTTP 410"
    assert listed["last_attempt_at"]

    monkeypatch.setattr(notifications.run_notifications, "deliver", lambda *a: None)
    assert client.post("/api/v1/notifications/ops/test?namespace=tenant-a").status_code == 200
    [listed] = client.get(URL).json()["data"]
    assert (listed["last_status"], listed["last_error"]) == ("sent", "")


def test_test_endpoint_is_capped_per_namespace(client, monkeypatch):
    client.post(URL, json={"name": "ops", "type": "webhook", "url": "https://hooks.example.com/a"})
    sent = []
    monkeypatch.setattr(notifications.run_notifications, "deliver", lambda *a: sent.append(a))
    monkeypatch.setattr(notifications, "_test_allowed", lambda _ns: False, raising=False)

    resp = client.post("/api/v1/notifications/ops/test?namespace=tenant-a")

    assert resp.status_code == 429
    assert sent == []
