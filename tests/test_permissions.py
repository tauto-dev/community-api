"""Unit tests for shared.security.permissions."""

import pytest

from shared.security.permissions import (
    INTERNAL_RESOURCE_TYPES,
    ROLE_RESOURCE_TYPES,
    ROOT_RESOURCE_TYPES,
    TENANT_RESOURCE_TYPES,
    TOKEN_RESOURCE_TYPES,
    filter_visible,
    has_required_permission,
    normalize_permission_value,
    normalize_role_endpoints,
)

# ── normalize_permission_value ────────────────────────────────────


class TestNormalizePermissionValue:
    def test_flag_string_canonical(self):
        assert normalize_permission_value("rwd") == "rwd"

    def test_flag_string_reorders(self):
        assert normalize_permission_value("dwr") == "rwd"

    def test_flag_string_deduplicates(self):
        assert normalize_permission_value("rrw") == "rw"

    def test_flag_string_empty(self):
        assert normalize_permission_value("") == ""

    def test_flag_string_single(self):
        assert normalize_permission_value("r") == "r"
        assert normalize_permission_value("w") == "w"
        assert normalize_permission_value("d") == "d"

    def test_flag_string_invalid(self):
        with pytest.raises(ValueError, match="Invalid permission flag"):
            normalize_permission_value("x")

    def test_action_array_all(self):
        assert normalize_permission_value(["read", "write", "delete"]) == "rwd"

    def test_action_array_single(self):
        assert normalize_permission_value(["read"]) == "r"

    def test_action_array_reorders(self):
        assert normalize_permission_value(["delete", "read"]) == "rd"

    def test_action_array_invalid(self):
        with pytest.raises(ValueError, match="Invalid action"):
            normalize_permission_value(["execute"])

    def test_invalid_type(self):
        with pytest.raises(ValueError):
            normalize_permission_value(42)


# ── normalize_role_endpoints ──────────────────────────────────────


class TestNormalizeRoleEndpoints:
    def test_valid_endpoints(self):
        result = normalize_role_endpoints({"projects": "rw", "runs": ["read"]})
        assert result == {"projects": "rw", "runs": "r"}

    def test_unknown_resource(self):
        with pytest.raises(ValueError, match="Invalid resource"):
            normalize_role_endpoints({"unknown_resource": "r"})

    def test_not_a_dict(self):
        with pytest.raises(ValueError, match="must be an object"):
            normalize_role_endpoints("rw")

    def test_empty_flags_excluded(self):
        result = normalize_role_endpoints({"projects": ""})
        assert "projects" not in result

    def test_all_role_resources_accepted(self):
        endpoints = {r: "r" for r in ROLE_RESOURCE_TYPES}
        result = normalize_role_endpoints(endpoints)
        assert set(result.keys()) == set(ROLE_RESOURCE_TYPES)

    def test_internal_resource_not_in_role_types(self):
        for r in INTERNAL_RESOURCE_TYPES:
            with pytest.raises(ValueError, match="Invalid resource"):
                normalize_role_endpoints({r: "r"})


# ── has_required_permission ───────────────────────────────────────


class TestHasRequiredPermission:
    def test_has_flag(self):
        assert has_required_permission("rwd", "r") is True
        assert has_required_permission("rwd", "w") is True
        assert has_required_permission("rwd", "d") is True

    def test_missing_flag(self):
        assert has_required_permission("r", "w") is False
        assert has_required_permission("rw", "d") is False

    def test_none_value(self):
        assert has_required_permission(None, "r") is False

    def test_action_array(self):
        assert has_required_permission(["read", "write"], "r") is True
        assert has_required_permission(["read"], "w") is False

    def test_invalid_flag_raises(self):
        with pytest.raises(ValueError, match="Invalid required permission flag"):
            has_required_permission("r", "x")

    def test_invalid_value_returns_false(self):
        assert has_required_permission("xyz", "r") is False


# ── filter_visible ────────────────────────────────────────────────


class TestFilterVisible:
    def test_removes_hidden(self):
        result = filter_visible(["a", "b", "c"], ["b"])
        assert result == ["a", "c"]

    def test_empty_hidden(self):
        result = filter_visible(["a", "b"], [])
        assert result == ["a", "b"]

    def test_all_hidden(self):
        result = filter_visible(["a", "b"], ["a", "b"])
        assert result == []

    def test_preserves_order(self):
        result = filter_visible(["c", "a", "b"], ["b"])
        assert result == ["c", "a"]


# ── Resource type registry sanity checks ─────────────────────────


class TestResourceTypeRegistries:
    def test_role_types_contain_tenant_and_root(self):
        for r in TENANT_RESOURCE_TYPES:
            assert r in ROLE_RESOURCE_TYPES
        for r in ROOT_RESOURCE_TYPES:
            assert r in ROLE_RESOURCE_TYPES

    def test_token_types_contain_all(self):
        for r in ROLE_RESOURCE_TYPES:
            assert r in TOKEN_RESOURCE_TYPES
        for r in INTERNAL_RESOURCE_TYPES:
            assert r in TOKEN_RESOURCE_TYPES

    def test_no_duplicates_in_role_types(self):
        assert len(ROLE_RESOURCE_TYPES) == len(set(ROLE_RESOURCE_TYPES))

    def test_no_duplicates_in_token_types(self):
        assert len(TOKEN_RESOURCE_TYPES) == len(set(TOKEN_RESOURCE_TYPES))
