import importlib
import importlib.util

import pytest

from shared.database.migrations import config


@pytest.mark.unit
def test_migration_config_imports_without_billing(monkeypatch, request):
    # The reload below evaluates the module under the patch: put it back afterwards, so
    # later tests never see a module imported "without billing".
    request.addfinalizer(lambda: importlib.reload(config))
    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: None if name == "billing" else real(name, *a)
    )
    importlib.reload(config)

    assert config.root_migration_env().name == "root"
    assert config.tenant_migration_env().name == "tenant"
    assert not hasattr(config, "billing_migration_env")
