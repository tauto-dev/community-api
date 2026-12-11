"""Autogenerate hooks shared by both env.py files.

- ``render_item`` makes generated PostgreSQL ENUM columns idempotent by
  rendering them as ``postgresql.ENUM(..., create_type=False)`` so a freshly
  generated migration never double-creates the type (the failure mode that
  motivated this refactor).
- ``include_object`` is a permissive filter with documented extension points
  for excluding reflected-only / extension-managed objects.
"""

from __future__ import annotations

import sqlalchemy as sa


def render_item(type_, obj, autogen_context) -> str | bool:
    """Render enum column types with ``create_type=False``.

    Returning ``False`` falls back to Alembic's default rendering for anything
    that is not an enum.
    """
    if type_ == "type" and isinstance(obj, sa.Enum):
        autogen_context.imports.add("from sqlalchemy.dialects import postgresql")
        values = ", ".join(repr(v) for v in obj.enums)
        return f"postgresql.ENUM({values}, name={obj.name!r}, create_type=False)"
    return False


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    """Decide whether an object participates in autogenerate comparison.

    Permissive by default.  Extend here to exclude objects Alembic should not
    manage, e.g.::

        if type_ == "table" and name in {"spatial_ref_sys"}:
            return False  # PostGIS extension table
        if type_ == "table" and reflected and compare_to is None:
            return False  # table in the DB but not in our models
    """
    return True
