"""
Shared fixtures for tenant route tests (``route_client`` lives in ``tests/unit/tenant/conftest.py``).
"""

from contextlib import contextmanager

import pytest
from sqlalchemy import event


@pytest.fixture
def count_queries(tenant_engine):
    """Context manager yielding a list that collects every SQL statement run inside it.

    Use it to pin query counts so N+1 regressions fail loudly.
    """

    @contextmanager
    def counting():
        statements: list[str] = []

        def record(_conn, _cursor, statement, *_args):
            statements.append(statement)

        event.listen(tenant_engine, "before_cursor_execute", record)
        try:
            yield statements
        finally:
            event.remove(tenant_engine, "before_cursor_execute", record)

    return counting
