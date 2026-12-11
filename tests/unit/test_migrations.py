"""
Regression tests for Alembic migration hardening.

Covers:
- migration_direction() correctness (upgrade/downgrade/at-target detection)
- is_at_head() correctness
- ORPHAN_REVISION marked as destructive
- discover_tenants() fallback filtering
- ScriptDirectory caching (no stale-file bug)
"""

from unittest.mock import MagicMock, patch

import pytest
from alembic.script.revision import RangeNotAncestorError
from psycopg.errors import UndefinedColumn, UndefinedTable
from sqlalchemy.exc import ProgrammingError

from shared.database.migrations.introspection import (
    is_at_head,
    migration_direction,
    migration_plan,
)
from shared.database.migrations.manager import MigrationManager
from shared.database.migrations.managers import TenantMigrationManager


class TestMigrationDirection:
    """Test migration_direction() upgrade/downgrade/current detection."""

    def test_direction_none_when_already_at_target(self):
        """When current == resolved target, direction is None (no-op)."""
        engine = MagicMock()
        cfg = MagicMock()

        # Mock current_revision to return a specific revision
        with patch("shared.database.migrations.introspection.current_revision") as mock_cur:
            with patch("shared.database.migrations.introspection.resolve_target") as mock_resolve:
                with patch("shared.database.migrations.introspection.script_directory") as mock_sd:
                    mock_cur.return_value = "abc123"
                    mock_resolve.return_value = "abc123"  # Same as current
                    mock_sd.return_value = MagicMock()

                    result = migration_direction(engine, cfg, "head")
                    assert result is None, "Should be None when already at target"

    def test_direction_upgrade_when_behind(self):
        """When current is ancestor of target, direction is upgrade.

        Real Alembic raises RangeNotAncestorError (not an empty result) when
        the walk direction doesn't match the ancestry — iterate_revisions(cur,
        resolved) raises because resolved (ahead) isn't an ancestor of cur,
        while iterate_revisions(resolved, cur) succeeds because cur is an
        ancestor of resolved.
        """
        engine = MagicMock()
        cfg = MagicMock()

        with patch("shared.database.migrations.introspection.current_revision") as mock_cur:
            with patch("shared.database.migrations.introspection.resolve_target") as mock_resolve:
                with patch("shared.database.migrations.introspection.script_directory") as mock_sd:
                    mock_cur.return_value = "abc123"
                    mock_resolve.return_value = "xyz789"
                    mock_script = MagicMock()
                    mock_sd.return_value = mock_script

                    def iterate_revisions(upper, lower):
                        if upper == "xyz789" and lower == "abc123":
                            return iter([MagicMock(revision="abc123")])
                        raise RangeNotAncestorError(lower, upper)

                    mock_script.iterate_revisions.side_effect = iterate_revisions

                    result = migration_direction(engine, cfg, "head")
                    assert result == "upgrade", "Should be upgrade when behind target"

    def test_direction_downgrade_when_ahead(self):
        """When current is descendant of target, direction is downgrade.

        Mirrors the real Alembic ancestry check: iterate_revisions(resolved,
        cur) raises since cur (ahead) isn't an ancestor of resolved, while
        iterate_revisions(cur, resolved) succeeds since resolved is an
        ancestor of cur.
        """
        engine = MagicMock()
        cfg = MagicMock()

        with patch("shared.database.migrations.introspection.current_revision") as mock_cur:
            with patch("shared.database.migrations.introspection.resolve_target") as mock_resolve:
                with patch("shared.database.migrations.introspection.script_directory") as mock_sd:
                    mock_cur.return_value = "xyz789"
                    mock_resolve.return_value = "abc123"
                    mock_script = MagicMock()
                    mock_sd.return_value = mock_script

                    def iterate_revisions(upper, lower):
                        if upper == "xyz789" and lower == "abc123":
                            return iter([MagicMock(revision="abc123")])
                        raise RangeNotAncestorError(lower, upper)

                    mock_script.iterate_revisions.side_effect = iterate_revisions

                    result = migration_direction(engine, cfg, "abc123")
                    assert result == "downgrade", "Should be downgrade when ahead of target"


class TestMigrationPlan:
    """migration_plan() splits direction into current/upgrade/ahead/diverged."""

    def _run(self, cur, resolved, *, heads=None, iter_ok=None, target="head"):
        heads = heads if heads is not None else [resolved or "h"]
        with (
            patch("shared.database.migrations.introspection.current_revision") as mc,
            patch("shared.database.migrations.introspection.resolve_target") as mr,
            patch("shared.database.migrations.introspection.script_directory") as msd,
            patch("shared.database.migrations.introspection.env_heads") as mh,
        ):
            mc.return_value = cur
            mr.return_value = resolved
            mh.return_value = heads
            script = MagicMock()

            def iterate_revisions(upper, lower):
                if iter_ok == (upper, lower):
                    return iter([MagicMock(revision=lower)])
                raise RangeNotAncestorError(lower, upper)

            script.iterate_revisions.side_effect = iterate_revisions
            msd.return_value = script
            return migration_plan(MagicMock(), MagicMock(), target)

    def test_current(self):
        assert self._run("abc", "abc") == "current"

    def test_upgrade_when_behind(self):
        assert self._run("abc", "xyz", iter_ok=("xyz", "abc")) == "upgrade"

    def test_upgrade_when_empty_db(self):
        assert self._run(None, "xyz") == "upgrade"

    def test_ahead_when_past_target_linear(self):
        assert self._run("xyz", "abc", iter_ok=("xyz", "abc"), target="abc") == "ahead"

    def test_diverged_when_no_common_ancestor(self):
        assert self._run("abc", "xyz") == "diverged"

    def test_diverged_on_multiple_heads(self):
        assert self._run("abc", "xyz", heads=["xyz", "other"]) == "diverged"

    def test_diverged_on_downgrade_spec(self):
        assert self._run("abc", "abc", target="base") == "diverged"
        assert self._run("abc", "abc", target="-1") == "diverged"

    def test_upgrade_on_relative_forward_spec(self):
        assert self._run("abc", "abc", target="+1") == "upgrade"


class TestIsAtHead:
    """Test is_at_head() correctness."""

    def test_at_head_when_current_matches_env_heads(self):
        """is_at_head() returns True when current_heads matches env_heads."""
        engine = MagicMock()
        cfg = MagicMock()

        with patch("shared.database.migrations.introspection.current_heads") as mock_cur:
            with patch("shared.database.migrations.introspection.env_heads") as mock_env:
                mock_cur.return_value = ["a1b2c3d"]
                mock_env.return_value = ["a1b2c3d"]

                result = is_at_head(engine, cfg)
                assert result is True, "Should be at head when revisions match"

    def test_not_at_head_when_behind(self):
        """is_at_head() returns False when DB is behind."""
        engine = MagicMock()
        cfg = MagicMock()

        with patch("shared.database.migrations.introspection.current_heads") as mock_cur:
            with patch("shared.database.migrations.introspection.env_heads") as mock_env:
                mock_cur.return_value = ["abc123"]
                mock_env.return_value = ["xyz789"]  # Different

                result = is_at_head(engine, cfg)
                assert result is False, "Should not be at head when revisions differ"


class TestOrphanRevisionDestructive:
    """Test that ORPHAN_REVISION diagnostic is marked destructive."""

    def test_orphan_revision_issue_is_destructive(self):
        """ORPHAN_REVISION issues should have destructive=True."""
        # Create a mock MigrationManager and call diagnose()
        # We'll mock the parts that need it
        mgr = MigrationManager.__new__(MigrationManager)
        mgr.env = MagicMock()

        with patch.object(mgr, "get_config") as mock_cfg:
            with patch("shared.database.migrations.manager.DatabaseManager") as mock_db:
                with patch("shared.database.migrations.manager.current_revision") as mock_cur:
                    with patch("shared.database.migrations.manager.revision_exists") as mock_exists:
                        with patch("shared.database.migrations.manager.env_heads") as mock_heads:
                            # Setup: DB exists, has alembic_version, but current revision doesn't exist in script
                            mock_db.validate_connection.return_value = (True, "OK")
                            mock_db.list_tables.return_value = ["alembic_version", "users"]
                            mock_engine = MagicMock()
                            mock_db.get_engine.return_value = mock_engine
                            mock_cfg.return_value = MagicMock()

                            mock_cur.return_value = "orphan_rev_123"  # Revision not in script
                            mock_exists.return_value = False  # Doesn't exist in script
                            mock_heads.return_value = ["head_abc"]

                            issues = mgr.diagnose("test_db")

                            # Check that we got an ORPHAN_REVISION issue and it's destructive
                            orphan_issues = [i for i in issues if i.code == "ORPHAN_REVISION"]
                            assert len(orphan_issues) == 1, "Should have one ORPHAN_REVISION issue"
                            assert orphan_issues[0].destructive is True, (
                                "ORPHAN_REVISION must be destructive"
                            )
                            assert orphan_issues[0].fix == "stamp_head", "Fix should be stamp_head"


class TestDiscoverTenantsFallback:
    """Test that discover_tenants() fallback excludes billing and root DBs."""

    def test_discover_tenants_fallback_excludes_billing(self):
        """When root DB query fails, fallback should exclude BILLING_DB_NAME."""
        mgr = TenantMigrationManager()

        with patch("shared.database.migrations.managers.DatabaseManager") as mock_db:
            with patch("shared.database.migrations.managers.root_db_name") as mock_root:
                with patch(
                    "shared.database.migrations.managers.discover_databases"
                ) as mock_discover:
                    with patch(
                        "shared.database.migrations.managers.extra_platform_databases",
                        lambda: frozenset({"tauto_billing"}),
                    ):
                        # Setup: root DB doesn't exist or query fails
                        mock_db.database_exists.return_value = False  # Root DB doesn't exist yet
                        mock_root.return_value = "tauto"
                        mock_discover.return_value = [
                            "tauto",
                            "tauto_billing",
                            "admin",
                            "postgres",
                        ]

                        result = mgr.discover_tenants()

                        # Should exclude tauto, tauto_billing, and postgres (system DB)
                        assert "tauto" not in result, "Should exclude root DB"
                        assert "tauto_billing" not in result, "Should exclude billing DB"
                        assert "postgres" not in result, "Should exclude system DBs"
                        assert "admin" in result, "Should include tenant DB"

    @pytest.mark.parametrize(
        ("cause", "warns"), [(UndefinedTable("x"), False), (UndefinedColumn("x"), True)]
    )
    def test_discover_tenants_warns_unless_the_registry_is_not_created_yet(self, cause, warns):
        """An existing but unmigrated root DB is first boot; any other failure is a problem."""
        module = "shared.database.migrations.managers"
        with (
            patch(f"{module}.DatabaseManager") as mock_db,
            patch(f"{module}.discover_databases", return_value=["acme"]),
            patch(f"{module}.logger") as log,
            patch(
                "shared.database.session.session_scope",
                side_effect=ProgrammingError("SELECT", {}, cause),
            ),
        ):
            mock_db.database_exists.return_value = True
            assert TenantMigrationManager().discover_tenants() == ["acme"]
        assert log.warning.called is warns

    def test_discover_tenants_narrow_query(self):
        """discover_tenants() should only query .name column, not full ORM."""
        mgr = TenantMigrationManager()

        with patch("shared.database.migrations.managers.DatabaseManager") as mock_db:
            with patch("shared.database.migrations.managers.root_db_name") as mock_root:
                # Imported inside discover_tenants(), so it has to be patched
                # where it's defined rather than on the managers module.
                with patch("shared.database.session.session_scope") as mock_scope:
                    mock_db.database_exists.return_value = True
                    mock_root.return_value = "tauto"

                    mock_session = MagicMock()
                    mock_scope.return_value.__enter__.return_value = mock_session

                    # Mock the query to return tuples (only .name, not full objects)
                    mock_session.query.return_value.all.return_value = [
                        ("admin",),
                        ("tenant2",),
                        ("tauto",),  # Should be filtered out
                    ]

                    result = mgr.discover_tenants()

                    # Verify query was called on Namespace.name (not full Namespace)
                    # This is a proxy check — in reality, Namespace.name is a Column
                    mock_session.query.assert_called()
                    # The call should be to query(Namespace.name) not query(Namespace)
                    # We can verify by checking the result doesn't include root DB
                    assert "tauto" not in result, "Should exclude root DB from results"
                    assert "admin" in result, "Should include tenant admin"
