"""
Simple serializer for SQLAlchemy models.
Shared between root and tenant APIs.
"""

from collections.abc import Collection
from datetime import datetime
from enum import Enum
from typing import Any


def serialize(
    obj: Any,
    exclude: list[str] | None = None,
    *,
    include: Collection[str] | None = None,
) -> dict[str, Any] | list[Any] | None:
    """
    Serialize SQLAlchemy model(s) to dict(s).
    Handles single objects and lists.

    ``include`` is an allowlist (typically ``SomeOut.model_fields``): only those
    columns/relationships are read, so unlisted attributes are never lazy-loaded
    and never leak into a response.
    """
    exclude = exclude or []

    if isinstance(obj, list):
        return [serialize(item, exclude, include=include) for item in obj]

    if obj is None:
        return None

    def skip(name: str) -> bool:
        return name in exclude or (include is not None and name not in include)

    result = {}
    for column in obj.__table__.columns:
        if skip(column.name):
            continue
        value = getattr(obj, column.name)

        # Handle datetime
        if isinstance(value, datetime):
            value = value.isoformat()

        # Handle Enum
        if isinstance(value, Enum):
            value = value.value

        result[column.name] = value

    # Handle relationships (simplified)
    _mapper = getattr(obj.__class__, "__mapper__", None)
    for rel_name in _mapper.relationships.keys() if _mapper is not None else []:
        if skip(rel_name):
            continue
        rel_value = getattr(obj, rel_name, None)
        if rel_value is not None:
            if isinstance(rel_value, list):
                result[rel_name] = [
                    item.name if hasattr(item, "name") else item.id for item in rel_value
                ]
            elif hasattr(rel_value, "name"):
                result[rel_name] = rel_value.name
            elif hasattr(rel_value, "id"):
                result[rel_name] = rel_value.id

    return result
