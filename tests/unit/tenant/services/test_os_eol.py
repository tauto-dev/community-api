from datetime import date

import pytest

from tenant.services.os_eol import eol_for

pytestmark = pytest.mark.unit


def test_release_past_its_eol_date_is_reported_eol():
    """A distro/version whose bundled EOL date is in the past is out of date."""
    status, eol_date = eol_for("Debian", "10", "10", today=date(2026, 9, 3))
    assert status == "eol"
    assert eol_date == date(2024, 6, 30)


def test_release_far_from_eol_is_supported():
    assert eol_for("Ubuntu", "22.04", "22", today=date(2026, 9, 3)) == (
        "supported",
        date(2027, 6, 1),
    )


def test_release_within_the_window_is_approaching():
    assert eol_for("Ubuntu", "22.04", "22", today=date(2027, 3, 1))[0] == "approaching"


def test_unknown_release_is_unknown_not_supported():
    assert eol_for("Debian", "99", "99", today=date(2026, 9, 3)) == ("unknown", None)
    assert eol_for("TotallyMadeUp", "1", None) == ("unknown", None)


def test_falls_back_to_major_when_exact_version_absent():
    """Ansible reports e.g. '8.9'; the table is keyed by major for RHEL-likes."""
    assert eol_for("RedHat", "8.9", "8", today=date(2026, 9, 3)) == (
        "supported",
        date(2029, 5, 31),
    )


def test_missing_distribution_is_unknown():
    assert eol_for("", None, None) == ("unknown", None)
    assert eol_for(None, "12", "12") == ("unknown", None)
