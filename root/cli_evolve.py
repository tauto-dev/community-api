"""``root.cli db evolve`` — the one-command migration workflow."""

from __future__ import annotations

import argparse
import logging

from shared.observability.logging import get_logger

logger = get_logger("root.cli")


# ═══════════════════════════════════════════════════════════════════════════
#  Command handlers
# ═══════════════════════════════════════════════════════════════════════════


def cmd_evolve(args: argparse.Namespace) -> int:
    from shared.cli.output import (
        C,
        banner,
        confirm,
        detail,
        fatal,
        header,
        info,
        short_rev,
        step,
        success,
        warn,
    )
    from shared.database.migrations import RootMigrationManager

    mgr = RootMigrationManager()
    auto_yes = args.yes
    dry_run = args.dry_run
    filter_drift = not args.no_filter
    db = mgr.database

    header("Tauto — Root Migration: evolve")

    total_steps = 6 if not dry_run else 4

    # ── Step 1: check connection ──────────────────────────────────────────
    step(1, total_steps, "Checking database connection…")
    ok, msg = mgr.validate_database()
    if not ok:
        fatal(f"Cannot connect to root database: {msg}")
        return 1

    st = mgr.get_status()
    rev_label = short_rev(st["current"])
    if st["up_to_date"]:
        success(f"{db}  (at {rev_label}, up to date)")
    else:
        warn(f"{db}  (at {rev_label}, behind head)")

    # ── Step 2: auto-upgrade if behind ────────────────────────────────────
    step(2, total_steps, "Ensuring database is at head…")
    if not st["up_to_date"]:
        pending = mgr.get_pending()
        info(f"{len(pending)} pending migration(s)")
        if auto_yes or confirm("Upgrade to head first?"):
            if mgr.upgrade():
                success(f"{db} upgraded to head")
            else:
                fatal("Failed to upgrade root database.")
                return 1
        else:
            fatal("Aborted — database must be at head before creating a revision.")
            return 1
    else:
        success("Database already at head")

    # ── Step 3: create revision ───────────────────────────────────────────
    step(3, total_steps, f"Creating revision: '{args.message}'…")

    # Autogenerate against a database built from the chain and nothing else —
    # the same rule tenant/cli.py follows.
    #
    # Diffing the live root database makes the revision a function of *that*
    # database's history. The local `tauto` was created with
    # metadata.create_all() rather than by the chain, so it lacks every unique
    # constraint and foreign key the chain adds and carries naive timestamps.
    # Diffing against it once proposed ~25 unrelated operations — which, written
    # into the shared chain, would then have been applied to every other root
    # database, including correct ones.
    #
    # `db plan` is deliberately left diffing the live database: "how does this
    # database differ from the models" is exactly how you diagnose that.
    info("Building a pristine reference database from the migration chain…")
    try:
        with mgr.pristine_reference() as ref_db:
            rev_id, stats = mgr.create_revision(
                message=args.message,
                autogenerate=True,
                database=ref_db,
                filter_drift=filter_drift,
            )
            # Computed inside the block: the reference database is dropped on
            # exit, so the preview has to be taken while it still exists.
            preview = mgr.get_schema_diff(ref_db) if rev_id else ([], False)
    except Exception as e:
        fatal(f"Could not prepare the autogenerate reference: {e}")
        return 1

    if stats.get("removed", 0) > 0:
        info(f"Filtered {stats['removed']} nullable-drift operation(s)")
        if logger.is_enabled_for(logging.DEBUG):
            for d in stats.get("details", []):
                detail(f"{C.DIM}{d}{C.RESET}")

    if rev_id is None:
        if stats.get("empty"):
            info("No meaningful schema changes detected.")
            banner("Nothing to do")
            return 0
        fatal("Failed to create revision.")
        return 1

    success(f"Created revision {C.BOLD}{rev_id}{C.RESET}")

    # ── Step 4: preview ───────────────────────────────────────────────────
    step(4, total_steps, "Analysing migration…")
    diffs, has_destructive = preview
    if diffs:
        real_lines = [
            line for line in diffs if not ("nullable:" in line and "NULL → NOT NULL" in line)
        ]
        drift_lines = [line for line in diffs if "nullable:" in line and "NULL → NOT NULL" in line]

        if real_lines:
            for line in real_lines:
                is_destr = any(d in line.lower() for d in ("drop", "remove"))
                prefix = f"  {C.RED}⚠{C.RESET} " if is_destr else f"  {C.GREEN}+{C.RESET} "
                print(f"  {prefix}{line}")

        if drift_lines:
            detail(
                f"{C.DIM}({len(drift_lines)} nullable-drift line(s) omitted — see 'db plan' for full view){C.RESET}"
            )
    else:
        info("No remaining schema diff")

    if has_destructive:
        warn("Migration includes DESTRUCTIVE operations")

    if dry_run:
        banner(f"Dry run complete — revision {rev_id} created but NOT applied")
        return 0

    # ── Step 5: apply ─────────────────────────────────────────────────────
    if not auto_yes:
        if not confirm(f"Apply revision {short_rev(rev_id)}?"):
            info("Aborted. Revision file created but not applied.")
            return 0

    step(5, total_steps, "Applying migration…")
    if not mgr.upgrade():
        fatal("Failed to apply migration.")
        return 1
    success(f"{db} → {short_rev(rev_id)}")

    # ── Step 6: verify ────────────────────────────────────────────────────
    step(6, total_steps, "Verifying…")
    final = mgr.get_status()
    if final["up_to_date"]:
        banner(f"Migration complete — {db} at head ({short_rev(rev_id)})")
        return 0
    fatal("Database is NOT at head after upgrade.")
    return 1
