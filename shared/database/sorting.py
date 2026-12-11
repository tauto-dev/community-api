"""
Safe ``ORDER BY`` for list endpoints driven by a client-supplied ``sort_by``.
"""

from collections.abc import Collection
from typing import Any

from sqlalchemy.orm import Query


def apply_sort(
    query: Query[Any],
    model: Any,
    sort_by: str,
    order: str,
    *,
    allowed: Collection[str],
    default: str = "createdAt",
) -> Query[Any]:
    """Order ``query`` by ``sort_by`` when it is an allowed column of ``model``.

    ``allowed`` is usually the list response model's ``model_fields``: only real
    columns the client can already see are sortable, so relationships, methods
    and secret columns (e.g. a password) are never used. Anything else falls back
    to ``default`` descending. The primary key breaks ties so OFFSET pages stay
    stable across requests.
    """
    columns = model.__table__.columns
    if sort_by in allowed and sort_by in columns:
        column = columns[sort_by]
        primary = column.desc() if order == "desc" else column.asc()
    else:
        primary = columns[default].desc()
    return query.order_by(primary, *model.__table__.primary_key.columns)
