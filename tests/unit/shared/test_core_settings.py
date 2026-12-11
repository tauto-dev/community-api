"""CoreSettings: one place for the shared secrets, and what makes them unsafe."""

import pytest

from shared.settings import CoreSettings

pytestmark = pytest.mark.unit

STRONG = "8f3k2Lq9ZpX7vR1tW5yB0nM4cJ6hD2sG"


def test_reads_the_environment(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", STRONG)
    monkeypatch.setenv("DEPLOYMENT_ENV", "Development")

    settings = CoreSettings()

    assert settings.secret_key == STRONG
    assert settings.is_development is True


def test_a_missing_fernet_key_is_unsafe_unless_the_app_stores_no_secrets(monkeypatch):
    monkeypatch.delenv("FERNET_SECRET_KEY", raising=False)
    settings = CoreSettings(secret_key=STRONG, internal_shared_secret=STRONG, jwt_public_key="k")

    assert settings.problems("verify") == ["FERNET_SECRET_KEY is unset"]
    assert settings.problems("verify", fernet=False) == []
