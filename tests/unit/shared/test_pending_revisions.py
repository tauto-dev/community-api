"""`db evolve` and `db upgrade` ask which revisions a database still lacks."""

from types import SimpleNamespace

import pytest

from shared.database.migrations import introspection

pytestmark = pytest.mark.unit


class _Scripts:
    """A three-revision chain, walked the way Alembic does: head down to base."""

    chain = ["a1", "b2", "c3"]

    def get_heads(self):
        return ["c3"]

    def walk_revisions(self, base="base", head="heads"):
        assert head == "heads", "the first argument is the base, the second the head"
        start = 0 if base == "base" else self.chain.index(base)
        for rev in reversed(self.chain[start:]):
            yield SimpleNamespace(revision=rev)


@pytest.mark.parametrize(
    ("current", "pending"),
    [(None, ["a1", "b2", "c3"]), ("a1", ["b2", "c3"]), ("b2", ["c3"]), ("c3", [])],
)
def test_pending_revisions_are_those_after_the_current_one(mocker, current, pending):
    mocker.patch.object(introspection, "current_revision", return_value=current)
    mocker.patch.object(introspection, "script_directory", return_value=_Scripts())

    assert introspection.pending_revisions(engine=None, cfg=None) == pending
