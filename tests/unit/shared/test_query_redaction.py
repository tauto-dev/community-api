"""Query strings are logged and exported to telemetry, and some carry
credentials: the SSO gate ticket, OAuth state and code, restore tokens."""

import pytest

from shared.middleware.logging_middleware import redact_query_string

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("raw", "logged"),
    [
        ("namespace=teamone&page=2", "namespace=teamone&page=2"),
        ("ticket=abc.def&namespace=teamone", "ticket=***&namespace=teamone"),
        ("state=s3&code=c0de&next=%2Fcore", "state=***&code=***&next=%2Fcore"),
        ("TOKEN=abc", "TOKEN=***"),
        ("barcode=123", "barcode=123"),
        ("", ""),
    ],
)
def test_sensitive_query_values_are_masked(raw, logged):
    assert redact_query_string(raw) == logged
