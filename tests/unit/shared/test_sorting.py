"""apply_sort only orders by allowed, visible columns."""

import pytest

from shared.database.sorting import apply_sort
from tenant.models.Project import Project

pytestmark = pytest.mark.unit

ALLOWED = {"name", "createdAt", "credential"}


@pytest.fixture
def projects(tenant_db):
    tenant_db.add_all([Project(name=n, path=p) for n, p in [("b", "1"), ("a", "3"), ("c", "2")]])
    tenant_db.flush()
    return tenant_db.query(Project)


def _names(query) -> list[str]:
    return [p.name for p in query.all()]


def test_sorts_by_allowed_column(projects):
    assert _names(apply_sort(projects, Project, "name", "asc", allowed=ALLOWED)) == ["a", "b", "c"]
    assert _names(apply_sort(projects, Project, "name", "desc", allowed=ALLOWED)) == ["c", "b", "a"]


@pytest.mark.parametrize(
    "sort_by",
    [
        "path",  # real column, but not in the allowlist
        "credential",  # allowed name, but a relationship, not a column
        "__class__",  # attribute, not a column
    ],
)
def test_disallowed_sort_falls_back_to_default(projects, sort_by):
    expected = _names(apply_sort(projects, Project, "createdAt", "desc", allowed=ALLOWED))
    assert _names(apply_sort(projects, Project, sort_by, "asc", allowed=ALLOWED)) == expected


def test_primary_key_breaks_ties(projects):
    sql = str(apply_sort(projects, Project, "name", "asc", allowed=ALLOWED).statement)
    assert sql.rstrip().endswith("projects.id")
