"""Every app create_app() returns must carry OTel HTTP instrumentation.

Each service's wsgi.py serves its own create_app() instance, so instrumenting
only the module-level `app` left the served app with no server spans and no
http_server_* metrics.
"""

import importlib

import pytest


@pytest.mark.parametrize("service", ["root", "tenant"])
def test_create_app_returns_instrumented_app(service):
    create_app = importlib.import_module(f"{service}.app").create_app

    assert create_app()._is_instrumented_by_opentelemetry is True
