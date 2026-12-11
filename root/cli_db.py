"""``root.cli db`` status, upgrade, downgrade, revision, history, stamp, init."""

from __future__ import annotations

import argparse

from shared.observability.logging import get_logger

logger = get_logger("root.cli")


def cmd_status(args: argparse.Namespace) -> int:
    from shared.cli.output import C, error, header, short_rev
    from shared.database.migrations import RootMigrationManager

    mgr = RootMigrationManager()
    ok, msg = mgr.validate_database()
    if not ok:
        error(f"Connection failed: {msg}")
        return 1

    st = mgr.get_status()
    if args.json:
        import json

        print(json.dumps({mgr.database: st}))
        return 0

    header(f"Root Database: {mgr.database}")
    rev = short_rev(st.get("current"))
    heads = ", ".join(st.get("heads", []))
    up = st.get("up_to_date", False)
    icon = f"{C.GREEN}✓{C.RESET}" if up else f"{C.YELLOW}⚠{C.RESET}"
    label = "up to date" if up else "behind head"
    print(f"  {icon}  current={rev}  head={short_rev(heads)}  [{label}]")
    return 0


def cmd_upgrade(args: argparse.Namespace) -> int:
    from shared.cli.output import banner, error, header
    from shared.database.migrations import RootMigrationManager

    mgr = RootMigrationManager()
    header(f"Upgrading root database to '{args.rev}'")
    if mgr.upgrade(revision=args.rev):
        banner(f"Root database upgraded to {args.rev}")
        return 0
    error("Failed to upgrade")
    return 1


def cmd_downgrade(args: argparse.Namespace) -> int:
    from shared.cli.output import banner, confirm, error, header, warn
    from shared.database.migrations import RootMigrationManager

    mgr = RootMigrationManager()
    header(f"Downgrading root database to '{args.rev}'")
    warn("This will roll back migrations")

    if not args.yes:
        if not confirm("Continue?", default=False):
            print("  Aborted.")
            return 0

    if mgr.downgrade(revision=args.rev):
        banner(f"Root database downgraded to {args.rev}")
        return 0
    error("Failed to downgrade")
    return 1


def cmd_revision(args: argparse.Namespace) -> int:
    from shared.cli.output import banner, error, header, info
    from shared.database.migrations import RootMigrationManager

    mgr = RootMigrationManager()
    autogenerate = not args.empty
    filter_drift = not args.no_filter

    header(f"Creating revision: '{args.message}'")
    info(f"Autogenerate: {'yes' if autogenerate else 'no (empty)'}")

    rev_id, stats = mgr.create_revision(
        message=args.message,
        autogenerate=autogenerate,
        database=mgr.database if autogenerate else None,
        filter_drift=filter_drift,
    )

    if stats.get("removed", 0) > 0:
        info(f"Filtered {stats['removed']} nullable-drift operation(s)")

    if rev_id:
        banner(f"Revision created: {rev_id}")
        info("Run 'python -m root.cli db upgrade' to apply.")
        return 0

    if stats.get("empty"):
        info("No meaningful schema changes — revision not created.")
        return 0

    error("Failed to create revision")
    return 1


def cmd_history(args: argparse.Namespace) -> int:
    from shared.cli.output import C, header, info
    from shared.database.migrations import RootMigrationManager

    mgr = RootMigrationManager()
    history = mgr.get_history()

    header(f"Migration History — root ({len(history)} revision{'s' if len(history) != 1 else ''})")
    if not history:
        info("No revisions found")
        return 0

    for rev in history:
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
    from shared.database.migrations import RootMigrationManager

    mgr = RootMigrationManager()
    if mgr.stamp(revision=args.rev, purge=args.purge):
        banner(f"Root database stamped → {args.rev}")
        return 0
    error("Failed to stamp")
    return 1


def cmd_init(args: argparse.Namespace) -> int:
    from shared.cli.output import banner, error
    from shared.database.migrations import RootMigrationManager

    mgr = RootMigrationManager()
    if mgr.init():
        banner("Root database initialised")
        return 0
    error("Failed to initialise root database")
    return 1
