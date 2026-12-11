"""Core names no billing database; the cloud package registers extra platform databases."""

import pytest

from shared.crypto import fernet
from shared.database.config import extra_platform_databases, register_platform_database
from shared.security.namespace_names import is_valid_namespace_name, reserved_namespaces

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _restore():
    from shared.database import config

    before = set(config._extra_platform_dbs)
    yield
    config._extra_platform_dbs.clear()
    config._extra_platform_dbs.update(before)


def test_a_registered_database_is_reserved_and_platform():
    assert is_valid_namespace_name("zzbilling")
    register_platform_database("zzbilling")
    assert "zzbilling" in extra_platform_databases()
    assert "zzbilling" in reserved_namespaces()
    assert not is_valid_namespace_name("zzbilling")
    assert "zzbilling" in fernet._platform_databases()


def test_core_has_no_billing_names():
    import pathlib

    for rel in ("database/config.py", "database/engine.py", "security/namespace_names.py"):
        text = (pathlib.Path(__file__).parents[3] / "shared" / rel).read_text().lower()
        assert "billing_db" not in text and "tauto_billing" not in text, rel
