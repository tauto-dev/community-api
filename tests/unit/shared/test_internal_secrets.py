"""Each service is called with that service's own internal secret."""

import pytest

from shared.security.internal_client import _headers

pytestmark = pytest.mark.unit


def test_the_callee_secret_is_sent(monkeypatch):
    monkeypatch.setenv("INTERNAL_SHARED_SECRET", "mine")
    monkeypatch.setenv("BILLING_INTERNAL_SECRET", "billing-only")

    assert _headers("BILLING_API_URL") == {"X-Internal-Secret": "billing-only"}


def test_development_falls_back_to_the_shared_value(monkeypatch):
    monkeypatch.setenv("INTERNAL_SHARED_SECRET", "shared")
    monkeypatch.delenv("TENANT_INTERNAL_SECRET", raising=False)

    assert _headers("TENANT_API_URL") == {"X-Internal-Secret": "shared"}
