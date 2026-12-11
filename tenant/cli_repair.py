"""``tenant.cli db repair`` and ``plan`` — diagnose, auto-fix, and raw schema diff."""

from __future__ import annotations

import argparse

from shared.observability.logging import get_logger

logger = get_logger("tenant.cli")


def cmd_repair(args: argparse.Namespace) -> int:
    from shared.cli.output import (
        C,
        banner,
        confirm,
        error,
        fatal,
        header,
        info,
        step,
        success,
    )
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()
    auto_yes = args.yes

    header("Tauto — Tenant Migration: repair")

    step(1, 2, "Running diagnostics…")

    all_issues = mgr.diagnose_all()
    total_issues = sum(len(v) for v in all_issues.values())

    if total_issues == 0:
        success("All tenant databases are healthy")
        banner("Nothing to repair")
        return 0

    for db, issues in all_issues.items():
        if not issues:
            success(f"{db} — OK")
        else:
            for iss in issues:
                icon = {"error": C.RED + "✗", "warn": C.YELLOW + "⚠", "info": C.DIM + "ℹ"}.get(
                    iss.level, "?"
                ) + C.RESET
                fix_hint = f"  → auto-fix: {iss.fix}" if iss.fix else ""
                print(f"  {icon}  {C.BOLD}{db}{C.RESET}: {iss.message}{fix_hint}")

    fixable = [(db, iss) for db, issues in all_issues.items() for iss in issues if iss.fix]

    if not fixable:
        info("No auto-fixable issues found. Manual intervention required.")
        return 1

    safe_fixes = [(db, iss) for db, iss in fixable if not iss.destructive]
    destructive_fixes = [(db, iss) for db, iss in fixable if iss.destructive]

    step(2, 2, f"Applying {len(fixable)} fix(es)…")

    # Apply safe fixes under bulk confirmation
    safe_applied = 0
    if safe_fixes:
        if not auto_yes:
            if not confirm(f"Apply {len(safe_fixes)} safe fix(es)?"):
                print("  Aborted.")
                return 0
        for db, iss in safe_fixes:
            if mgr.apply_fix(iss):
                success(f"{db}: {iss.fix} — done")
                safe_applied += 1
            else:
                error(f"{db}: {iss.fix} — failed")

    # Destructive fixes require explicit, separate confirmation
    destructive_applied = 0
    if destructive_fixes:
        force_stamp = hasattr(args, "force_stamp") and args.force_stamp
        confirm_msg = (
            f"WARNING: About to apply {len(destructive_fixes)} destructive fix(es).\n"
            f"These will ONLY mark the database claimed-ready WITHOUT running any migrations.\n"
            f"NO schema changes will be applied. Proceed?"
        )
        if not force_stamp and not auto_yes:
            if not confirm(confirm_msg):
                print("  Aborted destructive fixes.")
                if safe_applied > 0:
                    return 0
                return 1
        elif auto_yes and not force_stamp:
            info("Destructive fixes skipped in --yes mode. Use --force-stamp to apply them.")
            if safe_applied > 0:
                return 0
            return 1

        for db, iss in destructive_fixes:
            if mgr.apply_fix(iss):
                success(f"{db}: {iss.fix} — done (NO SCHEMA CHANGES)")
                destructive_applied += 1
            else:
                error(f"{db}: {iss.fix} — failed")

    total_applied = safe_applied + destructive_applied
    if total_applied == len(fixable):
        banner("All issues resolved")
        return 0
    if total_applied > 0:
        info(f"Partially resolved: {total_applied}/{len(fixable)} fixes applied")
        return 1
    fatal(f"All {len(fixable)} fix(es) failed")
    return 1


def cmd_plan(args: argparse.Namespace) -> int:
    from shared.cli.output import C, detail, error, header, info, warn
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()

    database = args.database
    if not database:
        tenants = mgr.discover_tenants()
        if not tenants:
            error("No tenant databases found")
            return 1
        database = tenants[0]
        info(f"Using '{database}' for comparison (all tenants share the same schema)")

    ok, msg = mgr.validate_database(database)
    if not ok:
        error(f"Connection failed: {msg}")
        return 1

    header(f"Schema Diff — {database}")

    diffs, has_destructive = mgr.get_schema_diff(database)
    if not diffs:
        info("No schema changes detected. Models match the database.")
        return 0

    # Separate nullable-only drift from real changes for the summary.
    drift_count = 0
    real_lines: list[str] = []
    drift_lines: list[str] = []
    for line in diffs:
        if "nullable:" in line and "NULL → NOT NULL" in line:
            drift_count += 1
            drift_lines.append(line)
        else:
            real_lines.append(line)

    # Show real changes first.
    if real_lines:
        info(f"{len(real_lines)} real change(s):")
        for line in real_lines:
            is_destr = any(d in line.lower() for d in ("drop", "remove"))
            prefix = f"  {C.RED}⚠{C.RESET} " if is_destr else f"  {C.GREEN}+{C.RESET} "
            print(f"  {prefix}{line}")

    # Show drift as a compact summary.
    if drift_count:
        info(
            f"{drift_count} nullable-drift change(s) "
            f"{C.DIM}(auto-filtered during revision){C.RESET}"
        )
        for line in drift_lines:
            detail(f"{C.DIM}{line}{C.RESET}")

    if has_destructive:
        warn("Includes DESTRUCTIVE operations — review carefully!")

    print()
    if drift_count and real_lines:
        info(
            f"Summary: {len(real_lines)} real + {drift_count} drift (filtered) = {len(diffs)} total"
        )
    elif drift_count and not real_lines:
        info("Only nullable drift detected — revision would be empty after filtering.")
    return 0
