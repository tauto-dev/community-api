"""Cloud-only tenant routers are registered only outside the community edition."""

from unittest.mock import patch

import pytest

# OpenAPI operations before the edition split (cloud must keep it).
CLOUD_ROUTE_COUNT = 166


def _paths():
    with (
        patch("shared.observability.telemetry.init_telemetry"),
        patch("shared.observability.telemetry.instrument_app"),
        patch("shared.observability.telemetry.is_metrics_enabled", return_value=False),
    ):
        from tenant.app import create_app

        spec = create_app().openapi()
    return {(m, p) for p, ops in spec["paths"].items() for m in ops}, set(spec["paths"])


@pytest.mark.cloud_only
def test_cloud_registers_saas_routes(monkeypatch):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    ops, paths = _paths()
    assert len(ops) == CLOUD_ROUTE_COUNT
    assert {"/api/v1/sso", "/api/v1/cluster", "/scim/v2/{namespace}/Users"} <= paths
    assert "/api/v1/connected-networks" in paths


def test_community_omits_saas_routes(community):
    _, paths = _paths()
    assert not {"/api/v1/sso", "/api/v1/cluster", "/scim/v2/{namespace}/Users"} & paths
    assert "/api/v1/connected-networks" not in paths
