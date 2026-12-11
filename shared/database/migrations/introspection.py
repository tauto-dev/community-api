"""Revision/database introspection helpers.

Read-only queries over the Alembic revision graph and the live database:
current revision, heads, pending revisions, schema diffs, database discovery,
and target/direction resolution used by the upgrade-only startup policy.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Literal

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.util.exc import CommandError
from sqlalchemy.engine import Engine
from sqlalchemy.schema import MetaData

from shared.database import DatabaseManager

from .config import script_directory

SYSTEM_DATABASES = {"postgres", "template0", "template1"}

MigrationPlan = Literal["current", "upgrade", "ahead", "diverged"]


def revision_exists(cfg: Config, rev_id: str) -> bool:
    try:
        return script_directory(cfg).get_revision(rev_id) is not None
    except (CommandError, Exception):
        return False


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn)
        return ctx.get_current_revision()


def current_heads(engine: Engine) -> Sequence[str]:
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn)
        return list(ctx.get_current_heads())


def env_heads(cfg: Config) -> Sequence[str]:
    return list(script_directory(cfg).get_heads())


def is_at_head(engine: Engine, cfg: Config) -> bool:
    return set(current_heads(engine)) == set(env_heads(cfg))


def pending_revisions(engine: Engine, cfg: Config) -> list[str]:
    """Return the list of revision ids between current and head."""
    cur = current_revision(engine)
    sd = script_directory(cfg)
    heads = sd.get_heads()
    if not heads:
        return []
    pending: list[str] = []
    # walk_revisions(base, head) walks from head down to base. The arguments
    # used to be swapped, which only worked when the database was at head and
    # raised RangeNotAncestorError as soon as it was behind.
    for rev in sd.walk_revisions(cur or "base", "heads"):
        if rev.revision != cur:
            pending.append(rev.revision)
    return list(reversed(pending))


def schema_diffs(engine: Engine, metadata: MetaData) -> list:
    with engine.connect() as conn:
        ctx = MigrationContext.configure(
            conn,
            opts={
                "target_metadata": metadata,
                "compare_type": True,
                "compare_server_default": True,
            },
        )
        return list(compare_metadata(ctx, metadata) or [])


def resolve_target(cfg: Config, target: str) -> str | None:
    """Resolve a target specifier to a concrete revision id.

    ``head`` (or empty) resolves to the script-directory head; ``base``
    resolves to ``None`` (no revision applied); any other value is returned
    unchanged (Alembic accepts partial ids and relative specifiers later).
    """
    if not target or target == "head":
        heads = env_heads(cfg)
        return heads[0] if heads else None
    if target == "base":
        return None
    return target


def migration_direction(engine: Engine, cfg: Config, target: str) -> str | None:
    """Decide whether reaching *target* requires an upgrade or a downgrade.

    Returns ``"upgrade"``, ``"downgrade"``, or ``None`` (already at target).
    Relative specifiers (``+N`` / ``-N``) short-circuit to the obvious
    direction.  Otherwise the revision graph is walked: if *target* is reachable
    moving forward from the current revision it is an upgrade, else a downgrade.
    """
    if target.startswith("+"):
        return "upgrade"
    if target.startswith("-") or target == "base":
        return "downgrade"

    resolved = resolve_target(cfg, target)
    cur = current_revision(engine)
    if cur == resolved:
        return None
    if resolved is None:
        return "downgrade"
    if cur is None:
        return "upgrade"

    sd = script_directory(cfg)
    # iterate_revisions(upper, lower) walks downward from upper to lower, and
    # raises RangeNotAncestorError if lower is not actually an ancestor of
    # upper — it does not return an empty list. So the direction is decided
    # by which order *doesn't* raise: if `cur` is an ancestor of `resolved`,
    # walking down from resolved reaches it → resolved is ahead → upgrade.
    try:
        list(sd.iterate_revisions(resolved, cur))
        return "upgrade"
    except Exception:
        pass

    # Otherwise check the opposite order: if `resolved` is an ancestor of
    # `cur`, walking down from cur reaches it → we are ahead of target →
    # downgrade.
    try:
        list(sd.iterate_revisions(cur, resolved))
        return "downgrade"
    except Exception:
        pass

    # Divergent branches, neither an ancestor of the other — treat
    # conservatively as a downgrade so the upgrade-only startup policy
    # refuses to act automatically.
    return "downgrade"


def migration_plan(engine: Engine, cfg: Config, target: str) -> MigrationPlan:
    """Classify what reaching *target* from the live DB requires — startup-only.

    Splits ``migration_direction``'s ``"downgrade"`` bucket so the startup path
    can tell "safe to boot" from "stop":

    - ``"current"``  — DB is exactly at *target*; nothing to do.
    - ``"upgrade"``  — *target* is reachable moving forward (or the DB is empty,
      or *target* is a ``+N`` relative spec). A migration must run.
    - ``"ahead"``    — the DB is past *target* on a linear chain (a rollback of
      app code without a DB downgrade). Upgrade-only policy leaves it alone; the
      app may still boot against it.
    - ``"diverged"`` — current and *target* are on different branches, the script
      directory has multiple heads, *target* does not resolve, or *target* is a
      ``-N`` / ``base`` downgrade spec. The app must NOT boot: the schema is not
      the one the code expects and no automatic action is safe.
    """
    if target.startswith("+"):
        return "upgrade"
    if target.startswith("-") or target == "base":
        return "diverged"

    if len(env_heads(cfg)) > 1:
        return "diverged"

    resolved = resolve_target(cfg, target)
    cur = current_revision(engine)
    if cur == resolved:
        return "current"
    if resolved is None:
        # target resolved to base but the DB has a revision → downgrade territory
        return "diverged"
    if cur is None:
        return "upgrade"

    sd = script_directory(cfg)
    # iterate_revisions(upper, lower) walks down from upper to lower and raises
    # if lower is not an ancestor of upper. So: if cur is an ancestor of
    # resolved, resolved is ahead → upgrade.
    try:
        list(sd.iterate_revisions(resolved, cur))
        return "upgrade"
    except Exception:
        pass
    try:
        list(sd.iterate_revisions(cur, resolved))
        return "ahead"
    except Exception:
        pass
    return "diverged"


def discover_databases() -> list[str]:
    return [db for db in DatabaseManager.list_databases() if db not in SYSTEM_DATABASES]


def discover_mysql_databases() -> list[str]:
    """Backward-compatible alias kept for existing call sites/imports."""
    return discover_databases()


def partition_existing_databases(
    databases: Iterable[str],
) -> tuple[list[str], list[str]]:
    existing: list[str] = []
    missing: list[str] = []
    for db in databases:
        try:
            (existing if DatabaseManager.database_exists(db) else missing).append(db)
        except Exception:
            existing.append(db)
    return existing, missing
