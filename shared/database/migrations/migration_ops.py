"""Core Alembic operations on one database: status, upgrade, downgrade, stamp,
revision creation. ``MigrationManager`` (``manager.py``) adds diagnostics.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager

from alembic import command
from alembic.config import Config

from shared.database import DatabaseManager
from shared.observability.logging import get_logger

from .config import MigrationEnv, make_alembic_config, script_directory
from .diff import format_diffs
from .drift import make_process_revision_directives
from .introspection import (
    current_revision,
    env_heads,
    is_at_head,
    migration_plan,
    pending_revisions,
    schema_diffs,
)

logger = get_logger(__name__)


class MigrationOps:
    """Low-level migration operations shared by root and tenant managers."""

    def __init__(self, env: MigrationEnv):
        self.env = env

    # ── config / introspection ────────────────────────────────────────────

    def get_config(self, database: str) -> Config:
        url = DatabaseManager.get_connection_url(database)
        return make_alembic_config(self.env, url)

    def get_status(self, database: str) -> dict:
        if not DatabaseManager.database_exists(database):
            return {
                "exists": False,
                "current": None,
                "heads": [],
                "up_to_date": False,
            }
        engine = DatabaseManager.get_engine(database)
        cfg = self.get_config(database)
        cur = current_revision(engine)
        heads = list(env_heads(cfg))
        return {
            "exists": True,
            "current": cur,
            "heads": heads,
            "up_to_date": is_at_head(engine, cfg),
        }

    def get_pending(self, database: str) -> list[str]:
        """Return revision ids that have not yet been applied."""
        if not DatabaseManager.database_exists(database):
            return []
        engine = DatabaseManager.get_engine(database)
        cfg = self.get_config(database)
        return pending_revisions(engine, cfg)

    def get_schema_diff(self, database: str) -> tuple[list[str], bool]:
        if not DatabaseManager.database_exists(database):
            return [], False
        engine = DatabaseManager.get_engine(database)
        diffs = schema_diffs(engine, self.env.metadata)
        return format_diffs(diffs)

    def get_history(self) -> list[dict]:
        """Walk the revision chain newest → oldest."""
        cfg = Config()
        cfg.set_main_option("script_location", self.env.script_location)
        sd = script_directory(cfg)
        heads_set = set(sd.get_heads())
        history: list[dict] = []
        for rev in sd.walk_revisions():
            history.append(
                {
                    "revision": rev.revision,
                    "down_revision": rev.down_revision,
                    "message": rev.doc or "(no message)",
                    "is_head": rev.revision in heads_set,
                    "is_base": rev.down_revision is None,
                }
            )
        return history

    # ── mutation operations ───────────────────────────────────────────────

    def upgrade(self, database: str, revision: str = "head") -> bool:
        if not DatabaseManager.database_exists(database):
            logger.error("manager.database_does_not_exist", database=database)
            return False
        try:
            cfg = self.get_config(database)
            command.upgrade(cfg, revision)
            logger.debug("manager.upgraded", database=database, revision=revision)
            return True
        except Exception as e:
            logger.error("manager.failed_upgrade", database=database, error=e)
            return False

    def upgrade_to_target(self, database: str, target: str = "head") -> tuple[bool, str]:
        """Move *database* toward *target*, but only ever upgrade.

        Returns ``(ok, status)`` where status is one of:

        - ``"current"``   — already at target, no-op, ``ok=True``.
        - ``"upgraded"``  — a migration ran, ``ok=True``.
        - ``"ahead"``     — DB is past target on a linear chain; left unchanged
          (upgrade-only policy), ``ok=True`` — the caller may still boot.
        - ``"diverged"``  — DB and target are on different branches / multiple
          heads / target unresolvable. ``ok=False`` — the caller must NOT boot.
        - ``"error"``     — ``command.upgrade`` raised. ``ok=False``.
        """
        if not DatabaseManager.database_exists(database):
            logger.error("manager.database_does_not_exist", database=database)
            return False, "error"
        engine = DatabaseManager.get_engine(database)
        cfg = self.get_config(database)
        plan = migration_plan(engine, cfg, target)
        if plan == "current":
            return True, "current"
        if plan == "ahead":
            logger.warning(
                "migration.db_ahead_of_target",
                database=database,
                target=target,
                current=current_revision(engine),
            )
            return True, "ahead"
        if plan == "diverged":
            logger.error(
                "migration.diverged",
                database=database,
                target=target,
                current=current_revision(engine),
                heads=list(env_heads(cfg)),
            )
            return False, "diverged"
        try:
            command.upgrade(cfg, target)
            logger.info("manager.upgraded_toward", database=database, target=target)
            return True, "upgraded"
        except Exception as e:
            logger.error("manager.failed_upgrade_target", database=database, target=target, error=e)
            return False, "error"

    def downgrade(self, database: str, revision: str = "-1") -> bool:
        if not DatabaseManager.database_exists(database):
            logger.error("manager.database_does_not_exist", database=database)
            return False
        try:
            cfg = self.get_config(database)
            command.downgrade(cfg, revision)
            logger.debug("manager.downgraded", database=database, revision=revision)
            return True
        except Exception as e:
            logger.error("manager.failed_downgrade", database=database, error=e)
            return False

    def stamp(self, database: str, revision: str = "head", purge: bool = False) -> bool:
        if not DatabaseManager.database_exists(database):
            logger.error("manager.database_does_not_exist", database=database)
            return False
        try:
            cfg = self.get_config(database)
            command.stamp(cfg, revision, purge=purge)
            logger.debug("manager.stamped", database=database, revision=revision)
            return True
        except Exception as e:
            logger.error("manager.failed_stamp", database=database, error=e)
            return False

    @contextmanager
    def pristine_reference(self) -> Generator[str, None, None]:
        """Yield the name of a throwaway database built purely from the chain.

        Autogenerate answers "how do the models differ from what the migrations
        produce?" — so the only honest thing to diff against is a database that
        the migrations, and nothing else, produced. Diffing against a live
        database instead makes the generated revision a function of *that*
        database's history: any drift it carries gets written into the shared
        chain and then applied to every other database, including the ones that
        were already correct.

        Dropped on the way out, including on failure. Named off the pid so two
        concurrent runs cannot collide, and prefixed so it is never mistaken for
        a namespace.
        """
        name = f"_migref_{os.getpid()}"
        if DatabaseManager.database_exists(name):
            DatabaseManager.drop_database(name)
        DatabaseManager.create_database(name)
        try:
            if not self.upgrade(name, "head"):
                raise RuntimeError(
                    f"Could not build reference database '{name}' from the migration chain"
                )
            yield name
        finally:
            try:
                DatabaseManager.drop_database(name)
            except Exception as e:  # noqa: BLE001 — cleanup must not mask the real error
                logger.warning("manager.could_not_drop_reference_database", name=name, error=e)

    def create_revision(
        self,
        message: str,
        autogenerate: bool = True,
        database: str | None = None,
        filter_drift: bool = True,
    ) -> tuple[str | None, dict]:
        """Create a new migration revision.

        Returns ``(revision_id | None, drift_filter_stats)``.
        """
        empty_stats: dict = {"removed": 0, "details": [], "empty": False}
        try:
            if autogenerate and database:
                if not DatabaseManager.database_exists(database):
                    logger.error("manager.database_does_not_exist_autogenerate", database=database)
                    return None, empty_stats
                cfg = self.get_config(database)
            else:
                cfg = Config()
                cfg.set_main_option("script_location", self.env.script_location)

            # Wire up the drift-filtering hook.
            cfg.attributes["filter_nullable_drift"] = filter_drift
            cfg.attributes["drift_filter_stats"] = empty_stats.copy()
            prd = make_process_revision_directives(cfg)

            script = command.revision(
                cfg,
                message=message,
                autogenerate=autogenerate,
                process_revision_directives=prd,
            )

            stats = cfg.attributes.get("drift_filter_stats", empty_stats)
            # Alembic returns a list when the directives hook ran, empty when it
            # dropped every operation (nothing to migrate): no revision then.
            if isinstance(script, list):
                script = next((s for s in script if s is not None), None)
            if script is None:
                return None, stats

            rev_id = script.revision if hasattr(script, "revision") else str(script)
            logger.debug("manager.created_revision", rev_id=rev_id)
            return rev_id, stats
        except Exception as e:
            logger.error("manager.failed_create_revision", error=e)
            return None, empty_stats

    # ── diagnostics ───────────────────────────────────────────────────────
