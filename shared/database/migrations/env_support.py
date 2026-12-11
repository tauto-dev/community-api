"""Shared Alembic ``env.py`` body for every migration scope.

The three ``migrations/<scope>/env.py`` files were ~100 near-identical lines
each. They now import :func:`run` and pass their :class:`MigrationEnv`; the only
per-scope differences (target metadata, the optional default-database fallback)
live on that descriptor.
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from .autogen import include_object, render_item
from .config import MigrationEnv


def _ensure_api_root_on_path() -> None:
    """Alembic's own CLI executes this file directly; make ``import root`` work.

    Runtime and the ``*.cli`` paths already have the package importable, so this
    is a no-op there.
    """
    api_root = os.path.dirname(  # api/
        os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    )
    if api_root not in sys.path:
        sys.path.insert(0, api_root)


def _get_url(env: MigrationEnv) -> str | None:
    """Caller-configured URL wins; else fall back to the scope's default DB.

    ``MigrationManager.get_config`` sets ``sqlalchemy.url`` per database, so
    honouring it is what lets ``upgrade("_migref_…")`` build *that* database.
    Tenant has no fallback (``default_db_name is None``) — its database name is
    only ever supplied per-invocation.
    """
    configured = context.config.get_main_option("sqlalchemy.url", None)
    if configured:
        return configured
    if env.default_db_name:
        from shared.database import DatabaseManager

        return DatabaseManager.get_connection_url(env.default_db_name)
    return None


def _run_offline(env: MigrationEnv) -> None:
    context.configure(
        url=_get_url(env),
        target_metadata=env.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _configure_and_run(env: MigrationEnv, connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=env.metadata,
        compare_type=True,
        compare_server_default=True,
        render_item=render_item,  # type: ignore[arg-type]  # autogen.render_item returns str|bool
        include_object=include_object,
        transaction_per_migration=True,
        process_revision_directives=context.config.attributes.get(
            "process_revision_directives", None
        ),
    )
    # transaction_per_migration manages a transaction per migration; do NOT wrap
    # in context.begin_transaction() or the outer txn negates isolation.
    context.run_migrations()


def _run_online(env: MigrationEnv) -> None:
    connectable = context.config.attributes.get("connection", None)
    if connectable is not None:
        _configure_and_run(env, connectable)
        return
    url = _get_url(env)
    if url is None:
        raise RuntimeError(
            f"No database URL for migration scope '{env.name}': set sqlalchemy.url "
            "on the Alembic config or pass a connection in config.attributes"
        )
    engine = create_engine(url, poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            _configure_and_run(env, connection)
    finally:
        engine.dispose()


def run(env: MigrationEnv) -> None:
    """Entry point for a scope's ``env.py``."""
    _ensure_api_root_on_path()
    if context.config.config_file_name is not None:
        fileConfig(context.config.config_file_name)
    if context.is_offline_mode():
        _run_offline(env)
    else:
        _run_online(env)
