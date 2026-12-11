"""Community edition has no email, so email notification targets are refused."""

import pytest

from tenant.routes.v1 import notifications

pytestmark = pytest.mark.unit

URL = "/api/v1/notifications?namespace=tenant-a"
EMAIL = {"name": "mail", "type": "email", "emails": ["a@example.com"]}


@pytest.fixture
def client(route_client, monkeypatch):
    monkeypatch.setattr(notifications, "_test_allowed", lambda _ns: True)
    return route_client(notifications)


def test_email_notification_target_rejected(community, client):
    r = client.post(URL, json=EMAIL)
    assert (r.status_code, r.json()["detail"]) == (422, "email_notifications_unavailable")

    client.post(URL, json={"name": "mail", "type": "webhook", "url": "https://hooks.example.com/a"})
    r = client.post("/api/v1/notifications/mail?namespace=tenant-a", json=EMAIL)
    assert (r.status_code, r.json()["detail"]) == (422, "email_notifications_unavailable")


@pytest.mark.cloud_only
def test_cloud_email_target_allowed(client):
    assert client.post(URL, json=EMAIL).status_code == 201
