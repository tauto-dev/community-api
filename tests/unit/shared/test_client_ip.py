"""A client can't choose the IP that rate limits and audit logs see."""

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from shared.cache.rate_limit_core import get_client_ip as limiter_client_ip
from shared.web.http import get_client_ip

pytestmark = pytest.mark.unit


def _client(trusted: str) -> TestClient:
    app = FastAPI()

    @app.get("/ip")
    def ip(request: Request):
        return {"ip": get_client_ip(request)}

    # What uvicorn wraps every app in (proxy_headers=True by default),
    # trusting FORWARDED_ALLOW_IPS. TestClient connects as "testclient".
    # uvicorn and Starlette type ASGI apps differently; the runtime contract is the same.
    return TestClient(ProxyHeadersMiddleware(app, trusted_hosts=trusted))  # type: ignore[arg-type]


def test_untrusted_peer_cannot_spoof_its_ip():
    resp = _client("127.0.0.1").get("/ip", headers={"X-Forwarded-For": "6.6.6.6"})

    assert resp.json()["ip"] == "testclient"


def test_trusted_proxy_hop_gives_the_real_client_not_the_leftmost():
    # A client sent "6.6.6.6"; the trusted proxy appended the real address.
    resp = _client("testclient").get("/ip", headers={"X-Forwarded-For": "6.6.6.6, 9.9.9.9"})

    assert resp.json()["ip"] == "9.9.9.9"


def test_limiter_uses_the_same_resolution():
    assert limiter_client_ip is get_client_ip
