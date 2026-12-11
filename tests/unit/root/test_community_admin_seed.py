from unittest.mock import patch

from root.services.admin_seed import seed_admin_namespace_roles, seed_admin_user


def test_community_ignores_platform_admin_bootstrap(community, monkeypatch):
    monkeypatch.setenv("TAUTO_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("TAUTO_ADMIN_EMAIL", "admin@x.test")
    monkeypatch.setenv("TAUTO_ADMIN_PASSWORD", "Whatever-123456!")
    with patch("shared.database.DatabaseManager.get_engine") as engine:
        seed_admin_user()
        seed_admin_namespace_roles()
    engine.assert_not_called()
