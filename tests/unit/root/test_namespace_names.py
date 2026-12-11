"""The tenant provisioner maps the tenant API answer for a namespace name."""

from unittest.mock import patch

import pytest

from root.services.tenant_provisioner import TenantProvisioner

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("status", "error"),
    [(201, None), (409, "NamespaceTaken"), (500, "RuntimeError"), (None, "RuntimeError")],
)
def test_provisioner_maps_the_tenant_api_answer(status, error):
    """Root ships no tenant code: the tenant API creates and migrates the DB."""
    with patch(
        "root.services.tenant_provisioner.internal_call", return_value=(status, None)
    ) as call:
        try:
            TenantProvisioner().provision_tenant("newteam")
            raised = None
        except Exception as exc:  # noqa: BLE001
            raised = type(exc).__name__

    assert raised == error
    assert call.call_args.args[:3] == (
        "POST",
        "TENANT_API_URL",
        "/internal/v1/tenant/provision/newteam",
    )
