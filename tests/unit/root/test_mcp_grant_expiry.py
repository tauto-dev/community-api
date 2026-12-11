"""MCP OAuth refresh tokens end with their grant, however often they rotate."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from root.services.mcp_oauth_provider import GRANT_MAX_AGE, _grant_expired

pytestmark = pytest.mark.unit


def _grant(age: timedelta, naive: bool = False):
    created = datetime.now(UTC) - age
    return SimpleNamespace(createdAt=created.replace(tzinfo=None) if naive else created)


def test_a_fresh_grant_refreshes():
    assert _grant_expired(_grant(timedelta(days=1))) is False


def test_a_grant_past_its_lifetime_does_not():
    assert _grant_expired(_grant(GRANT_MAX_AGE + timedelta(minutes=1))) is True


def test_naive_timestamps_are_read_as_utc():
    assert _grant_expired(_grant(GRANT_MAX_AGE + timedelta(minutes=1), naive=True)) is True


@pytest.mark.parametrize(
    ("uri", "ok"),
    [
        ("https://client.example.com/callback", True),
        ("http://127.0.0.1:8765/callback", True),
        ("http://localhost:3334/cb", True),
        ("http://evil.example.com/cb", False),
        ("javascript:alert(1)", False),
        ("myapp://callback", False),
    ],
)
def test_only_https_or_loopback_redirects_can_register(uri, ok):
    from root.services.mcp_oauth_provider import _allowed_redirect

    assert _allowed_redirect(uri) is ok
