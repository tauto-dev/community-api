"""The partial index on active runs only serves the reconciler while its
predicate matches the statuses the reconciler excludes."""

import pytest

from tenant.models.Run import Run
from tenant.services.run_state import TERMINAL_STATUSES

pytestmark = pytest.mark.unit


def test_the_active_runs_index_excludes_exactly_the_terminal_statuses():
    index = next(i for i in Run.__table__.indexes if i.name == "ix_runs_active")
    predicate = str(index.dialect_options["postgresql"]["where"])

    listed = ", ".join(f"'{status}'" for status in TERMINAL_STATUSES)
    assert predicate == f"status NOT IN ({listed})"
