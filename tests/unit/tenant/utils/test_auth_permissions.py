"""Which permission a request path needs."""

import pytest

pytestmark = pytest.mark.unit


def test_launching_a_play_needs_the_runs_permission():
    from tenant.utils.auth_permissions import resolve_permission_blueprints

    assert resolve_permission_blueprints("/api/v1/plays/deploy/run") == ["runs"]
    assert resolve_permission_blueprints("/api/v1/plays/deploy/cancel/job-1") == ["runs"]
    assert resolve_permission_blueprints("/api/v1/plays/deploy") == ["plays"]
    assert resolve_permission_blueprints("/api/v1/plays/run") == ["plays"]
