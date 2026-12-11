"""``tenant.cli db evolve`` — the one-command migration workflow."""

from __future__ import annotations

import argparse
import logging
from contextlib import AbstractContextManager, nullcontext

from shared.observability.logging import get_logger

logger = get_logger("tenant.cli")


# ═══════════════════════════════════════════════════════════════════════════
#  Command handlers
# ═══════════════════════════════════════════════════════════════════════════


def cmd_evolve(args: argparse.Namespace) -> int:
    """Full lifecycle: check → upgrade if behind → revision → apply → verify."""
    from shared.cli.output import (
        C,
        banner,
        confirm,
        detail,
        error,
        fatal,
        header,
        info,
        short_rev,
        step,
        success,
        warn,
    )
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()
    auto_yes = args.yes
    dry_run = args.dry_run
    filter_drift = not args.no_filter

    header("Tauto — Tenant Migration: evolve")

    # ── Step 1: discover & check connections ──────────────────────────────
    total_steps = 6 if not dry_run else 4
    step(1, total_steps, "Discovering tenant databases…")

    tenants = mgr.discover_tenants()
    if not tenants:
        fatal("No tenant databases found.", hint="Create a namespace first.")
        return 1

    for t in tenants:
        st = mgr.get_status(t)
        if not st["exists"]:
            error(f"{t} — database not found")
            continue
        rev_label = short_rev(st["current"])
        if st["up_to_date"]:
            success(f"{t}  (at {rev_label}, up to date)")
        else:
            warn(f"{t}  (at {rev_label}, behind head)")

    # ── Step 2: auto-upgrade lagging databases ────────────────────────────
    step(2, total_steps, "Ensuring all databases are at head…")

    any_behind = False
    for t in tenants:
        st = mgr.get_status(t)
        if st["exists"] and not st["up_to_date"]:
            any_behind = True
            pending = mgr.get_pending(t)
            info(f"{t} has {len(pending)} pending migration(s)")
            if auto_yes or confirm(f"Upgrade '{t}' to head first?"):
                if mgr.upgrade(t):
                    success(f"{t} upgraded to head")
                else:
                    error(f"Failed to upgrade {t}")
                    fatal(
                        f"Cannot proceed — '{t}' is not at head.",
                        hint=f"Run: python -m tenant.cli db upgrade --db {t}",
                    )
                    return 1
            else:
                fatal("Aborted — databases must be at head before creating a revision.")
                return 1

    if not any_behind:
        success("All databases already at head")

    # ── Step 3: create revision ───────────────────────────────────────────
    step(3, total_steps, f"Creating revision: '{args.message}'…")

    # Autogenerate against a database built from the chain and nothing else.
    # Picking a live tenant makes the revision a function of that tenant's
    # drift, which then gets applied to every other tenant — including the ones
    # that were already correct. `--db` still forces a specific database for the
    # cases where comparing against real drift is the actual intent.
    if args.database:
        warn(
            f"Autogenerating against live database '{args.database}' — "
            "its own drift will be written into the revision."
        )
        ref_ctx: AbstractContextManager[str] = nullcontext(args.database)
    else:
        info("Building a pristine reference database from the migration chain…")
        ref_ctx = mgr.pristine_reference()

    try:
        with ref_ctx as ref_db:
            rev_id, stats = mgr.create_revision(
                message=args.message,
                autogenerate=True,
                database=ref_db,
                filter_drift=filter_drift,
            )
            # Taken inside the block: `pristine_reference()` drops the reference
            # database on exit, so a preview computed afterwards was diffing a
            # database that no longer existed.
            preview = mgr.get_schema_diff(ref_db) if rev_id else ([], False)
    except Exception as e:
        fatal(f"Could not prepare the autogenerate reference: {e}")
        return 1

    # Report drift filtering
    if stats.get("removed", 0) > 0:
        info(
            f"Filtered {stats['removed']} nullable-drift operation(s) "
            f"(harmless ORM ↔ DB divergence)"
        )
        if logger.is_enabled_for(logging.DEBUG):
            for d in stats.get("details", []):
                detail(f"{C.DIM}{d}{C.RESET}")

    if rev_id is None:
        if stats.get("empty"):
            info("No meaningful schema changes detected — nothing to migrate.")
            info("Your models already match the database.")
            banner("Nothing to do")
            return 0
        else:
            fatal(
                "Failed to create revision.",
                hint="Check the error messages above. Is the database accessible?",
            )
            return 1

    success(f"Created revision {C.BOLD}{rev_id}{C.RESET}")

    # ── Step 4: preview ───────────────────────────────────────────────────
    step(4, total_steps, "Analysing migration…")

    diffs, has_destructive = preview
    if diffs:
        # Separate drift from real changes for clarity.
        real_lines = [
            line for line in diffs if not ("nullable:" in line and "NULL → NOT NULL" in line)
        ]
        drift_lines = [line for line in diffs if "nullable:" in line and "NULL → NOT NULL" in line]

        if real_lines:
            for line in real_lines:
                is_destructive = any(d in line.lower() for d in ("drop", "remove"))
                prefix = f"  {C.RED}⚠{C.RESET} " if is_destructive else f"  {C.GREEN}+{C.RESET} "
                print(f"  {prefix}{line}")

        if drift_lines:
            detail(
                f"{C.DIM}({len(drift_lines)} nullable-drift line(s) omitted — see 'db plan' for full view){C.RESET}"
            )
    else:
        info("No remaining schema diff (changes captured in revision)")

    if has_destructive:
        warn("Migration includes DESTRUCTIVE operations (DROP/REMOVE)")

    if dry_run:
        banner(f"Dry run complete — revision {rev_id} created but NOT applied")
        return 0

    # ── Step 5: apply ─────────────────────────────────────────────────────
    if not auto_yes:
        if not confirm(
            f"Apply revision {short_rev(rev_id)} to all {len(tenants)} tenant database(s)?"
        ):
            info("Aborted. The revision file has been created but not applied.")
            info("Run 'python -m tenant.cli db upgrade' when ready.")
            return 0

    step(5, total_steps, f"Applying to {len(tenants)} database(s)…")

    failures = 0
    for t in tenants:
        if mgr.upgrade(t):
            success(f"{t} → {short_rev(rev_id)}")
        else:
            error(f"{t} — upgrade failed")
            failures += 1

    # ── Step 6: verify ────────────────────────────────────────────────────
    step(6, total_steps, "Verifying…")

    all_ok = True
    for t in tenants:
        st = mgr.get_status(t)
        if st["up_to_date"]:
            success(f"{t} at head")
        else:
            error(f"{t} NOT at head (current: {short_rev(st['current'])})")
            all_ok = False

    if all_ok and failures == 0:
        banner(f"Migration complete — all {len(tenants)} databases at head ({short_rev(rev_id)})")
        return 0
    else:
        fatal(f"{failures} database(s) failed to upgrade.")
        return 1
