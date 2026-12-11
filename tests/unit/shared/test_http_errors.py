"""The HTTPException envelope: string fields for the frontend, headers kept."""

import json

import pytest
from fastapi import HTTPException

from shared.cache.rate_limit_core import RateLimitExceeded
from shared.web.errors import http_exception_response
from tenant.services.monitor_admission import capacity_error

pytestmark = pytest.mark.unit


def _render(exc):
    response = http_exception_response(exc)
    return response, json.loads(response.body)


def test_string_detail_is_unchanged():
    response, body = _render(HTTPException(404, "Runner 'eu' not found."))

    assert response.status_code == 404
    assert body == {"error": "Runner 'eu' not found.", "message": "Runner 'eu' not found."}


def test_capacity_error_gets_string_message_and_keeps_retry_after():
    response, body = _render(capacity_error("monitor"))

    assert response.status_code == 503
    assert body["message"] == "Run monitor capacity is unavailable; retry later."
    assert body["error"] == "run_capacity_exhausted"
    assert body["detail"]["retryable"] is True
    assert response.headers["retry-after"] == "5"


def test_rate_limit_error_message_is_a_string():
    response, body = _render(RateLimitExceeded(retry_after=30, limit=10, reset_time=0))

    assert body["message"] == "Too many requests. Please try again later."
    assert response.headers["retry-after"] == "30"
