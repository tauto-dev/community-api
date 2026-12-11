"""Tenant API CLI — Database Migration Management.

Provides a smart, self-healing migration workflow for the multi-tenant
databases.  The recommended single command is ``evolve`` which handles the
full lifecycle: check → auto-upgrade → create revision → filter drift →
preview → apply → verify.

Usage examples
──────────────
  uv run python -m tenant.cli db evolve "add foo table"        # One-command workflow
  uv run python -m tenant.cli db evolve "add foo" --yes        # Non-interactive (CI)
  uv run python -m tenant.cli db evolve "add foo" --dry-run    # Create revision only
  uv run python -m tenant.cli db status                        # All tenant DB statuses
  uv run python -m tenant.cli db upgrade                       # Apply pending to all
  uv run python -m tenant.cli db upgrade --db admin            # Apply to one tenant
  uv run python -m tenant.cli db downgrade --db admin           # Roll back one step
  uv run python -m tenant.cli db revision "msg"                # Create revision only
  uv run python -m tenant.cli db history                       # Show revision chain
  uv run python -m tenant.cli db repair                        # Diagnose & auto-fix
  uv run python -m tenant.cli db stamp --db admin --rev head   # Manual stamp
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import NoReturn

from shared.observability.logging import get_logger

os.environ.setdefault("TAUTO_SERVICE", "tenant")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(name)s  %(levelname)s  %(message)s",
)
logger = get_logger("tenant.cli")

# Suppress noisy Alembic runtime logs (Context impl, DDL assumptions, etc.)
logging.getLogger("alembic.runtime.migration").setLevel(logging.WARNING)
logging.getLogger("alembic.runtime.setup").setLevel(logging.WARNING)
logging.getLogger("alembic.autogenerate.compare").setLevel(logging.WARNING)

from tenant.cli_db import (  # noqa: E402
    cmd_discover,
    cmd_downgrade,
    cmd_history,
    cmd_init,
    cmd_revision,
    cmd_stamp,
    cmd_status,
    cmd_upgrade,
)
from tenant.cli_evolve import cmd_evolve  # noqa: E402
from tenant.cli_repair import cmd_plan, cmd_repair  # noqa: E402

# ═══════════════════════════════════════════════════════════════════════════
#  Argument parser
# ═══════════════════════════════════════════════════════════════════════════


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tenant.cli",
        description="Tauto — Tenant Database Migration CLI",
    )
    sub = p.add_subparsers(dest="command")

    db = sub.add_parser("db", help="Database migration commands")
    db_sub = db.add_subparsers(dest="action")

    # ── evolve (the star of the show) ─────────────────────────────────────
    ev = db_sub.add_parser(
        "evolve",
        help="One-command workflow: revision → review → apply",
    )
    ev.add_argument("message", help="Migration message (e.g. 'add foo table')")
    ev.add_argument(
        "--db",
        dest="database",
        help="Tenant DB used for autogenerate comparison (default: first found)",
    )
    ev.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Non-interactive — skip confirmation prompts",
    )
    ev.add_argument(
        "--dry-run",
        action="store_true",
        help="Create revision only — do NOT apply to databases",
    )
    ev.add_argument(
        "--no-filter",
        action="store_true",
        help="Disable drift filter (keep nullable-only changes)",
    )

    # ── status ────────────────────────────────────────────────────────────
    st = db_sub.add_parser("status", help="Show migration status")
    st.add_argument("--db", dest="database", help="Specific tenant database")
    st.add_argument("--json", action="store_true")

    # ── upgrade ───────────────────────────────────────────────────────────
    up = db_sub.add_parser("upgrade", help="Apply pending migrations")
    up.add_argument("--db", dest="database", help="Specific tenant (default: all)")
    up.add_argument("--rev", default="head", help="Target revision (default: head)")

    # ── downgrade ─────────────────────────────────────────────────────────
    dg = db_sub.add_parser("downgrade", help="Roll back migrations")
    dg.add_argument("--db", dest="database", required=True)
    dg.add_argument("--rev", default="-1", help="Target revision (default: -1)")
    dg.add_argument("--yes", "-y", action="store_true")

    # ── revision ──────────────────────────────────────────────────────────
    rv = db_sub.add_parser("revision", help="Create a migration revision (no apply)")
    rv.add_argument("message", help="Revision message")
    rv.add_argument("--db", dest="database")
    rv.add_argument("--empty", action="store_true", help="Create empty revision")
    rv.add_argument("--no-filter", action="store_true")

    # ── history ───────────────────────────────────────────────────────────
    db_sub.add_parser("history", help="Show the migration revision chain")

    # ── repair ────────────────────────────────────────────────────────────
    rp = db_sub.add_parser("repair", help="Diagnose and auto-fix common issues")
    rp.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Confirm safe fixes; requires --force-stamp for destructive fixes",
    )
    rp.add_argument(
        "--force-stamp",
        action="store_true",
        help="Apply destructive fixes (stamp_head) that claim DB state without running migrations",
    )

    # ── plan ──────────────────────────────────────────────────────────────
    pl = db_sub.add_parser("plan", help="Show raw schema diff (model vs DB)")
    pl.add_argument("--db", dest="database")

    # ── stamp ─────────────────────────────────────────────────────────────
    sm = db_sub.add_parser("stamp", help="Manually stamp a database revision")
    sm.add_argument("--db", dest="database", required=True)
    sm.add_argument("--rev", default="head")
    sm.add_argument("--purge", action="store_true")

    # ── discover ──────────────────────────────────────────────────────────
    db_sub.add_parser("discover", help="List discovered tenant databases")

    # ── init ──────────────────────────────────────────────────────────────
    ini = db_sub.add_parser("init", help="Initialise a new tenant database")
    ini.add_argument("--db", dest="database", required=True)

    return p


# ═══════════════════════════════════════════════════════════════════════════
#  Entry point
# ═══════════════════════════════════════════════════════════════════════════

_HANDLERS = {
    "evolve": cmd_evolve,
    "status": cmd_status,
    "upgrade": cmd_upgrade,
    "downgrade": cmd_downgrade,
    "revision": cmd_revision,
    "history": cmd_history,
    "repair": cmd_repair,
    "plan": cmd_plan,
    "stamp": cmd_stamp,
    "discover": cmd_discover,
    "init": cmd_init,
}


def main() -> NoReturn:
    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(0)

    if args.command == "db":
        action = getattr(args, "action", None)
        if not action:
            parser.parse_args(["db", "--help"])
            sys.exit(0)
        handler = _HANDLERS.get(action)
        if handler:
            sys.exit(handler(args))
        print(f"Unknown action: {action}")
        sys.exit(1)

    print(f"Unknown command: {args.command}")
    sys.exit(1)


if __name__ == "__main__":
    main()
