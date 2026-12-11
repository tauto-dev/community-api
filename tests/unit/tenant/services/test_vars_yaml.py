import pytest
from fastapi import HTTPException

from tenant.services.vars_yaml import parse_vars_yaml, require_vars_yaml

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("raw", [None, "", "   \n", "# just a comment\n"])
def test_empty_or_comment_only_yaml_means_no_variables(raw):
    assert parse_vars_yaml(raw) == {}
    assert require_vars_yaml(raw) == (raw or "")


def test_mapping_keeps_yaml_types():
    assert parse_vars_yaml("port: 8080\nusers: [a, b]\nmsg: hello world") == {
        "port": 8080,
        "users": ["a", "b"],
        "msg": "hello world",
    }


@pytest.mark.parametrize("raw", ["- a\n- b", "just a string", "foo: [bar"])
def test_non_mapping_or_broken_yaml_is_rejected_with_422(raw):
    with pytest.raises(ValueError):
        parse_vars_yaml(raw)
    with pytest.raises(HTTPException) as exc_info:
        require_vars_yaml(raw)
    assert exc_info.value.status_code == 422
