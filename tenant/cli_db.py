"""``tenant.cli db`` status, upgrade, downgrade, revision, history, stamp, discover, init."""

from __future__ import annotations

import argparse

from shared.observability.logging import get_logger

logger = get_logger("tenant.cli")


def cmd_status(args: argparse.Namespace) -> int:
    from shared.cli.output import error, header, info
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()

    if args.database:
        st = mgr.get_status(args.database)
        if args.json:
            import json

            print(json.dumps({args.database: st}))
            return 0
        header(f"Tenant Database: {args.database}")
        if not st["exists"]:
            error("Database not found")
            return 1
        _print_single_status(args.database, st)
        return 0

    all_st = mgr.get_all_status()
    if args.json:
        import json

        print(json.dumps(all_st))
        return 0

    header(f"Tenant Database Status ({len(all_st)} database{'s' if len(all_st) != 1 else ''})")
    if not all_st:
        info("No tenant databases found")
        return 0

    for db_name, st in all_st.items():
        _print_single_status(db_name, st)
    return 0


def _print_single_status(db_name: str, st: dict) -> None:
    from shared.cli.output import C, error, short_rev

    if not st.get("exists"):
        error(f"{db_name} — not found")
        return

    rev = short_rev(st.get("current"))
    heads = ", ".join(st.get("heads", [])) or "(none)"
    up = st.get("up_to_date", False)

    icon = f"{C.GREEN}✓{C.RESET}" if up else f"{C.YELLOW}⚠{C.RESET}"
    label = "up to date" if up else "behind head"
    print(
        f"  {icon}  {C.BOLD}{db_name}{C.RESET}  current={rev}  head={short_rev(heads)}  [{label}]"
    )


def cmd_upgrade(args: argparse.Namespace) -> int:
    from shared.cli.output import banner, error, header, info, success
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()
    rev = args.rev

    if args.database:
        header(f"Upgrading tenant '{args.database}'")
        if mgr.upgrade(args.database, revision=rev):
            banner(f"'{args.database}' upgraded to {rev}")
            return 0
        error(f"Failed to upgrade '{args.database}'")
        return 1

    header("Upgrading all tenant databases")
    results = mgr.upgrade_all(revision=rev)
    if not results:
        info("No tenant databases found")
        return 0

    ok = sum(1 for v in results.values() if v)
    fail = len(results) - ok
    for db, s in results.items():
        (success if s else error)(f"{db}")

    if fail == 0:
        banner(f"All {ok} databases upgraded to {rev}")
    else:
        error(f"{fail}/{len(results)} failed")
    return 0 if fail == 0 else 1


def cmd_downgrade(args: argparse.Namespace) -> int:
    from shared.cli.output import banner, confirm, error, header, warn
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()

    header(f"Downgrading tenant '{args.database}'")
    warn(f"This will roll back to revision '{args.rev}'")

    if not args.yes:
        if not confirm("Continue?", default=False):
            print("  Aborted.")
            return 0

    if mgr.downgrade(args.database, revision=args.rev):
        banner(f"'{args.database}' downgraded to {args.rev}")
        return 0
    error(f"Failed to downgrade '{args.database}'")
    return 1


def cmd_revision(args: argparse.Namespace) -> int:
    from shared.cli.output import C, banner, detail, error, header, info
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()
    autogenerate = not args.empty
    filter_drift = not args.no_filter

    header(f"Creating revision: '{args.message}'")

    database = args.database
    if autogenerate and not database:
        tenants = mgr.discover_tenants()
        if tenants:
            database = tenants[0]
            info(f"Using '{database}' for autogenerate comparison")
        else:
            error("No tenant databases found. Use --db or --empty.")
            return 1

    info(f"Autogenerate: {'yes' if autogenerate else 'no (empty)'}")
    if autogenerate:
        info(f"Drift filter: {'on' if filter_drift else 'off'}")

    rev_id, stats = mgr.create_revision(
        message=args.message,
        autogenerate=autogenerate,
        database=database if autogenerate else None,
        filter_drift=filter_drift,
    )

    if stats.get("removed", 0) > 0:
        info(f"Filtered {stats['removed']} nullable-drift operation(s)")
        for d in stats.get("details", []):
            detail(f"{C.DIM}{d}{C.RESET}")

    if rev_id:
        banner(f"Revision created: {rev_id}")
        info("Run 'python -m tenant.cli db upgrade' to apply.")
        return 0

    if stats.get("empty"):
        info("No meaningful schema changes — revision not created.")
        return 0

    error("Failed to create revision")
    return 1


def cmd_history(args: argparse.Namespace) -> int:
    from shared.cli.output import C, header, info
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()
    history = mgr.get_history()

    header(
        f"Migration History — tenant ({len(history)} revision{'s' if len(history) != 1 else ''})"
    )

    if not history:
        info("No revisions found")
        return 0

    for _i, rev in enumerate(history):
        rid = rev["revision"][:12] if len(rev["revision"]) > 12 else rev["revision"]
        msg = rev["message"]
        tags = []
        if rev["is_head"]:
            tags.append(f"{C.GREEN}HEAD{C.RESET}")
        if rev["is_base"]:
            tags.append(f"{C.BLUE}BASE{C.RESET}")
        tag_str = f"  ({', '.join(tags)})" if tags else ""
        print(f"  {C.BOLD}{rid}{C.RESET}  {msg}{tag_str}")

    return 0


def cmd_stamp(args: argparse.Namespace) -> int:
    from shared.cli.output import banner, error
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()
    if mgr.stamp(args.database, revision=args.rev, purge=args.purge):
        banner(f"'{args.database}' stamped → {args.rev}")
        return 0
    error(f"Failed to stamp '{args.database}'")
    return 1


def cmd_discover(args: argparse.Namespace) -> int:
    from shared.cli.output import header, info
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()
    tenants = mgr.discover_tenants()

    header(f"Discovered Tenant Databases ({len(tenants)})")
    if tenants:
        for t in tenants:
            print(f"  • {t}")
    else:
        info("No tenant databases found")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    from shared.cli.output import banner, error
    from shared.database.migrations import TenantMigrationManager

    mgr = TenantMigrationManager()
    if mgr.init(args.database):
        banner(f"Tenant database '{args.database}' initialised")
        return 0
    error(f"Failed to initialise '{args.database}'")
    return 1
