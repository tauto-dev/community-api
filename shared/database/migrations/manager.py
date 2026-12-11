"""Base migration manager — low-level Alembic operations.

Wraps the ``alembic.command`` API with status/diagnose/upgrade/downgrade
helpers used by both the root and tenant managers and the CLIs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from shared.database import DatabaseManager
from shared.observability.logging import get_logger

from .introspection import (
    current_revision,
    env_heads,
    is_at_head,
    pending_revisions,
    revision_exists,
)
from .migration_ops import MigrationOps

logger = get_logger(__name__)

# Suppress Alembic's "Running upgrade …" / "Generating …" INFO chatter without
# the fragile ``cfg.cmd_opts.quiet`` monkey-patch.  Applied once at import.
for _alembic_logger in ("alembic.runtime.migration", "alembic.runtime.setup", "alembic"):
    logging.getLogger(_alembic_logger).setLevel(logging.WARNING)


@dataclass
class DiagnosticIssue:
    level: str  # "error" | "warn" | "info"
    code: str  # machine-readable tag
    message: str  # human description
    fix: str | None = None  # "upgrade" | "stamp_head" | "init" | None
    database: str = ""
    destructive: bool = False  # True if fix runs no DDL, only marks claimed state (e.g. stamp_head)


class MigrationManager(MigrationOps):
    """Migration operations plus diagnosis and automatic fixes."""

    def diagnose(self, database: str) -> list[DiagnosticIssue]:
        """Run health checks on *database*, returning a (possibly empty) list."""
        issues: list[DiagnosticIssue] = []

        if not DatabaseManager.database_exists(database):
            issues.append(
                DiagnosticIssue(
                    level="error",
                    code="DB_MISSING",
                    message=f"Database '{database}' does not exist",
                    fix="init",
                    database=database,
                )
            )
            return issues

        ok, msg = DatabaseManager.validate_connection(database)
        if not ok:
            issues.append(
                DiagnosticIssue(
                    level="error",
                    code="CONNECTION_FAILED",
                    message=msg,
                    database=database,
                )
            )
            return issues

        engine = DatabaseManager.get_engine(database)
        cfg = self.get_config(database)

        tables = DatabaseManager.list_tables(database)
        has_version_table = "alembic_version" in tables
        cur = current_revision(engine)

        if not has_version_table and tables:
            # Deliberately no auto-fix. Stamping head here would *assert* the
            # schema is current rather than verify it, and a database that got
            # its tables from somewhere other than the chain (an old create_all,
            # a partial restore) then permanently reports "at head" while
            # missing whatever those skipped revisions would have built —
            # foreign keys, unique constraints, column types. That failure is
            # silent and unrecoverable without hand-written repair, so it needs
            # a human who can compare the schema against a pristine reference
            # (see `pristine_reference`) and decide.
            issues.append(
                DiagnosticIssue(
                    level="error",
                    code="NO_VERSION_TABLE",
                    message=(
                        "Has tables but no alembic_version table — provenance unknown. "
                        "Stamping head would hide any schema the migrations never built; "
                        "verify against a pristine database before stamping manually."
                    ),
                    fix=None,
                    database=database,
                )
            )
            return issues

        if not tables:
            issues.append(
                DiagnosticIssue(
                    level="info",
                    code="EMPTY_DB",
                    message="Database is empty — needs initialisation",
                    fix="init",
                    database=database,
                )
            )
            return issues

        if cur and not revision_exists(cfg, cur):
            issues.append(
                DiagnosticIssue(
                    level="error",
                    code="ORPHAN_REVISION",
                    message=f"Stamped at '{cur}' which is not in the migration scripts",
                    fix="stamp_head",
                    destructive=True,
                    database=database,
                )
            )
            return issues

        heads = env_heads(cfg)
        if not is_at_head(engine, cfg):
            pend = pending_revisions(engine, cfg)
            issues.append(
                DiagnosticIssue(
                    level="warn",
                    code="BEHIND_HEAD",
                    message=(
                        f"At '{cur or '(none)'}', head is "
                        f"'{heads[0] if heads else '?'}' "
                        f"({len(pend)} pending)"
                    ),
                    fix="upgrade",
                    database=database,
                )
            )

        return issues

    def apply_fix(self, issue: DiagnosticIssue) -> bool:
        """Attempt to automatically resolve a diagnosed issue."""
        db = issue.database
        if issue.fix == "upgrade":
            return self.upgrade(db)
        if issue.fix == "stamp_head":
            return self.stamp(db, "head", purge=True)
        if issue.fix == "init":
            if not DatabaseManager.database_exists(db):
                try:
                    DatabaseManager.create_database(db)
                except Exception as e:
                    logger.error("manager.could_not_create_database", db=db, error=e)
                    return False
            return self.upgrade(db)
        return False
