"""create_revision: what Alembic's command.revision returns, read as a revision id or none."""

from types import SimpleNamespace

import pytest

from shared.database.migrations import migration_ops
from shared.database.migrations.migration_ops import MigrationOps

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("returned", "rev_id"),
    [
        (None, None),
        ([], None),  # the drift filter dropped every operation: nothing to migrate
        ([None], None),
        (SimpleNamespace(revision="abc123"), "abc123"),
        ([SimpleNamespace(revision="abc123")], "abc123"),
    ],
)
def test_create_revision_reads_alembic_result(monkeypatch, returned, rev_id):
    monkeypatch.setattr(migration_ops.command, "revision", lambda *a, **k: returned)
    monkeypatch.setattr(migration_ops, "make_process_revision_directives", lambda cfg: None)
    ops = MigrationOps(SimpleNamespace(script_location="migrations/tenant"))  # type: ignore[arg-type]

    assert ops.create_revision("msg", autogenerate=False)[0] == rev_id
