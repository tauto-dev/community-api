"""env_flag reads both spellings; anything else is the default, not False."""

import pytest

from shared.env import env_flag

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("raw", ["true", "TRUE", " 1 ", "yes", "on"])
def test_truthy(raw):
    assert env_flag("X", default=False, environ={"X": raw}) is True


@pytest.mark.parametrize("raw", ["false", "0", "No", "off"])
def test_falsy(raw):
    assert env_flag("X", default=True, environ={"X": raw}) is False


@pytest.mark.parametrize("default", [True, False])
@pytest.mark.parametrize("raw", [None, "", "  ", "ture", "enabled"])
def test_unset_empty_or_unknown_is_the_default(raw, default):
    environ = {} if raw is None else {"X": raw}
    assert env_flag("X", default=default, environ=environ) is default
