"""ResponseModel turns legacy NULLs into field defaults instead of failing validation."""

import pytest
from pydantic import ValidationError

from shared.web.schemas import ResponseModel

pytestmark = pytest.mark.unit


class Row(ResponseModel):
    name: str
    description: str = ""
    forks: int = 5
    note: str | None = None


def test_null_in_defaulted_field_becomes_default():
    row = Row.model_validate({"name": "a", "description": None, "forks": None})
    assert (row.description, row.forks) == ("", 5)


def test_nullable_field_keeps_null():
    assert Row.model_validate({"name": "a", "note": None}).note is None


def test_null_in_required_field_still_fails():
    with pytest.raises(ValidationError):
        Row.model_validate({"name": None})
