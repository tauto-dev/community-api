"""Cloud-only routers are registered only outside the community edition."""

from unittest.mock import patch

import pytest

# OpenAPI (method, path) operations before the edition split (cloud must keep it).
CLOUD_ROUTE_COUNT = 63

CLOUD_ONLY = {
    ("POST", "/api/v1/sso/gate-ticket"),
    ("POST", "/api/v1/namespaces/{name}/leave"),
    ("POST", "/api/v1/auth/otp/send"),
    ("POST", "/api/v1/auth/register/verify"),
    ("POST", "/api/v1/users/me/set-password"),
    ("POST", "/api/v1/namespaces"),
    ("DELETE", "/api/v1/namespaces/{name}"),
}


def _pairs():
    with (
        patch("shared.observability.telemetry.init_telemetry"),
        patch("shared.observability.telemetry.instrument_app"),
        patch("shared.observability.telemetry.is_metrics_enabled", return_value=False),
    ):
        from root.app import create_app

        spec = create_app().openapi()
    return {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}


@pytest.mark.cloud_only
def test_cloud_registers_saas_routes(monkeypatch):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    pairs = _pairs()
    assert len(pairs) == CLOUD_ROUTE_COUNT
    assert pairs >= CLOUD_ONLY


def test_community_omits_saas_routes(community):
    pairs = _pairs()
    assert not CLOUD_ONLY & pairs
    assert ("POST", "/api/v1/auth/login") in pairs
