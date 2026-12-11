"""Schema-diff formatting for ``plan`` / preview commands.

Converts Alembic ``compare_metadata`` output into human-readable lines and
flags destructive operations.
"""

from __future__ import annotations

from collections.abc import Sequence


def _fmt_column(col) -> str:
    name = getattr(col, "name", "?")
    col_type = getattr(getattr(col, "type", None), "__class__", type("?", (), {})).__name__
    nullable = getattr(col, "nullable", None)
    null_s = "" if nullable is None else (" NULL" if nullable else " NOT NULL")
    return f"{name} {col_type}{null_s}".strip()


DESTRUCTIVE_OPS = {
    "remove_table",
    "remove_column",
    "remove_index",
    "remove_constraint",
    "drop_table",
    "drop_column",
    "drop_index",
    "drop_constraint",
}


def _default_repr(clause) -> str:
    """Human-readable string for a DefaultClause or value."""
    if clause is False or clause is None:
        return "(none)"
    # DefaultClause wraps an inner element in .arg
    arg = getattr(clause, "arg", None)
    if arg is not None:
        # TextClause (literal SQL) or func (like now())
        text = getattr(arg, "text", None)
        if text is not None:
            return str(text)
        name = getattr(arg, "name", None)
        if name:
            return f"{name}()"
        return str(arg)
    # Plain text or other value
    text = getattr(clause, "text", None)
    if text is not None:
        return str(text)
    return str(clause)


def format_diffs(diffs: Sequence) -> tuple[list[str], bool]:
    """Format raw Alembic autogenerate diff tuples into readable lines.

    Alembic's ``compare_metadata`` returns a ``list[list[tuple]]`` where each
    inner list groups related changes for a single column (e.g. a nullable
    change bundled with a default change).

    Returns ``(lines, has_destructive)``.
    """
    lines: list[str] = []
    has_destructive = False

    def _process_tuple(t: tuple) -> str | None:
        """Convert a single diff tuple into a human-friendly string."""
        nonlocal has_destructive
        if not t or not isinstance(t, tuple):
            return None

        op = str(t[0])

        if op in DESTRUCTIVE_OPS or op.startswith(("remove_", "drop_")):
            has_destructive = True

        try:
            # ---- structural ops ------------------------------------------------
            if op == "add_table":
                return f"ADD TABLE {t[1].name}"
            if op == "remove_table":
                return f"DROP TABLE {t[1].name}"
            if op == "add_column":
                return f"ADD COLUMN {t[2]}.{_fmt_column(t[3])}"
            if op == "remove_column":
                return f"DROP COLUMN {t[2]}.{getattr(t[3], 'name', '?')}"
            if op in ("add_index", "remove_index"):
                action = "ADD" if op == "add_index" else "DROP"
                return f"{action} INDEX {getattr(t[1], 'name', '?')}"
            if op in ("add_constraint", "remove_constraint"):
                action = "ADD" if op == "add_constraint" else "DROP"
                return f"{action} CONSTRAINT {getattr(t[1], 'name', '?')}"

            # ---- modify ops (column-level) ------------------------------------
            # Tuple format: (op, schema, table, column, existing, old, new)
            table = t[2] if len(t) > 2 else "?"
            col = t[3] if len(t) > 3 else "?"
            old = t[5] if len(t) > 5 else None
            new = t[6] if len(t) > 6 else None

            if op == "modify_nullable":
                direction = "NULL → NOT NULL" if old is True else "NOT NULL → NULL"
                return f"ALTER {table}.{col} nullable: {direction}"

            if op == "modify_default":
                old_s = _default_repr(old)
                new_s = _default_repr(new)
                return f"ALTER {table}.{col} default: {old_s} → {new_s}"

            if op == "modify_type":
                return f"ALTER {table}.{col} type: {old} → {new}"

            if op == "modify_comment":
                old_s = old or "(none)"
                new_s = new or "(none)"
                return f"ALTER {table}.{col} comment: '{old_s}' → '{new_s}'"

            # Generic modify fallback
            return f"ALTER {table}.{col} ({op})"

        except Exception:
            return repr(t)

    for diff_group in diffs:
        # diff_group is usually a list of related tuples or a single tuple.
        if isinstance(diff_group, list):
            for item in diff_group:
                line = _process_tuple(item) if isinstance(item, tuple) else None
                if line:
                    lines.append(line)
        elif isinstance(diff_group, tuple):
            line = _process_tuple(diff_group)
            if line:
                lines.append(line)

    return lines, has_destructive
