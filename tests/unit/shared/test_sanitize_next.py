"""Post-login redirects stay on this site, whatever the browser does to the URL."""

import pytest

from shared.web.http import sanitize_next

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "value",
    [
        "//evil.com",
        "/\\evil.com",  # browsers read "\" as "/"
        "/\\t/evil.com",
        "/\t/evil.com",  # browsers drop tabs and newlines
        "/\n/evil.com",
        "https://evil.com",
        "javascript:alert(1)",
        "evil.com",
    ],
)
def test_off_site_targets_fall_back_to_root(value):
    assert sanitize_next(value) == "/"


def test_same_site_path_is_kept():
    assert sanitize_next("/core/acme?tab=runs") == "/core/acme?tab=runs"
