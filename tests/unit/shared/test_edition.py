import pytest

from shared.env import (
    assert_edition_config,
    community_namespace,
    configured_frontend_url,
    edition,
    is_community,
)

pytestmark = pytest.mark.unit


def test_edition_defaults_to_cloud(monkeypatch):
    monkeypatch.delenv("TAUTO_EDITION", raising=False)
    assert edition() == "cloud"
    assert not is_community()


def test_edition_community_case_insensitive(monkeypatch):
    monkeypatch.setenv("TAUTO_EDITION", " Community ")
    assert edition() == "community"
    assert is_community()


def test_edition_rejects_unknown_value(monkeypatch):
    monkeypatch.setenv("TAUTO_EDITION", "comunity")
    with pytest.raises(RuntimeError, match="TAUTO_EDITION"):
        edition()


@pytest.mark.parametrize("flag", ["BILLING_ENABLED", "NAMESPACE_PURGE_ENABLED"])
def test_community_refuses_saas_flags(community, monkeypatch, flag):
    monkeypatch.setenv(flag, "true")
    with pytest.raises(RuntimeError, match=flag):
        assert_edition_config()


def test_community_requires_frontend_url(community, monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "")
    with pytest.raises(RuntimeError, match="FRONTEND_URL"):
        assert_edition_config()


def test_community_valid_config_and_cloud_noop(community, monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://tauto.test/")
    assert_edition_config()
    assert configured_frontend_url() == "https://tauto.test"
    monkeypatch.delenv("TAUTO_EDITION")
    monkeypatch.setenv("BILLING_ENABLED", "true")
    assert_edition_config()


def test_community_namespace_default_and_override(monkeypatch):
    monkeypatch.delenv("COMMUNITY_NAMESPACE", raising=False)
    assert community_namespace() == "community"
    monkeypatch.setenv("COMMUNITY_NAMESPACE", "acme")
    assert community_namespace() == "acme"


def test_default_community_namespace_is_valid(monkeypatch):
    from shared.security.namespace_names import is_valid_namespace_name

    monkeypatch.delenv("COMMUNITY_NAMESPACE", raising=False)
    assert is_valid_namespace_name(community_namespace())


def test_reserved_community_namespace_refused_at_startup(monkeypatch):
    monkeypatch.setenv("TAUTO_EDITION", "community")
    monkeypatch.setenv("FRONTEND_URL", "https://tauto.test")
    monkeypatch.setenv("COMMUNITY_NAMESPACE", "default")
    with pytest.raises(RuntimeError, match="COMMUNITY_NAMESPACE"):
        assert_edition_config()
