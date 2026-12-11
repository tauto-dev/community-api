import pytest

from shared.security.permissions import ROLE_RESOURCE_TYPES
from tenant.services.permissions_catalog import get_role_blueprint_types

pytestmark = pytest.mark.unit


def test_get_role_blueprint_types_returns_role_resources_copy():
    result = get_role_blueprint_types()

    assert result == ROLE_RESOURCE_TYPES
    assert result is not ROLE_RESOURCE_TYPES

    result.append("extra")
    assert "extra" not in ROLE_RESOURCE_TYPES
