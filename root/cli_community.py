"""``root.cli community grant-admin|reset-2fa|delete-user``: operator recovery for the community edition.

Run on the server, so no sign-in is needed. Each command prints one line and
never a secret; the audit row has actor ``cli``.
"""

from __future__ import annotations

import argparse

from fastapi import HTTPException

from root.services import community
from root.services.account_deletion import delete_own_account
from root.services.audit_events import record
from root.services.tenant_provisioner import TenantProvisioner
from shared.cache import NamespaceCache
from shared.database import ROOT_DB_NAME
from shared.database.session import session_scope
from shared.env import is_community
from shared.models.User import User
from shared.models.UserTOTP import UserTOTP
from shared.security.user_sessions import end_sessions

NOT_COMMUNITY = "community edition only"


AMBIGUOUS = "ambiguous user: matches an email and a different user's name; use the email"


def _find(db, who: str) -> User | None:
    """Email first, then exact name. Raises LookupError when it would be a guess."""
    by_email = db.query(User).filter(User.email == who.strip().lower()).first()
    by_name = db.query(User).filter(User.name == who).limit(2).all()
    if by_email is not None:
        if any(u.id != by_email.id for u in by_name):
            raise LookupError(AMBIGUOUS)
        return by_email
    if len(by_name) > 1:
        raise LookupError("ambiguous user: several users share that name; use the email")
    return by_name[0] if by_name else None


def cmd_grant_admin(args: argparse.Namespace) -> int:
    if not is_community():
        print(NOT_COMMUNITY)
        return 2
    with session_scope(ROOT_DB_NAME) as db:
        try:
            user = _find(db, args.user)
        except LookupError as e:
            print(e)
            return 1
        if user is None:
            print("user not found")
            return 1
        if user.disabled_at is not None:
            print("user is disabled")
            return 1
        ns = community.get_namespace(db)
        if ns not in user.namespaces:
            user.namespaces.append(ns)
        # Get-or-create the membership and the admin role (same call as first registration).
        TenantProvisioner().create_initial_admin(ns.name, user.name, user.id)
        record(db, None, "community.grant_admin", "user", user.id)
        db.commit()
        NamespaceCache.invalidate_user(user.id)
        print(f"{user.name} is now an admin")
    return 0


def cmd_reset_2fa(args: argparse.Namespace) -> int:
    if not is_community():
        print(NOT_COMMUNITY)
        return 2
    with session_scope(ROOT_DB_NAME) as db:
        try:
            user = _find(db, args.user)
        except LookupError as e:
            print(e)
            return 1
        if user is None:
            print("user not found")
            return 1
        # Backup codes live on the same row.
        db.query(UserTOTP).filter_by(user_id=user.id).delete()
        end_sessions(db, user.id)
        record(db, None, "community.reset_2fa", "user", user.id)
        db.commit()
        print(f"2FA reset for {user.name}; their sessions were ended")
    return 0


def cmd_delete_user(args: argparse.Namespace) -> int:
    """Erase an account for good (frees the email and name). Refuses the last admin."""
    if not is_community():
        print(NOT_COMMUNITY)
        return 2
    with session_scope(ROOT_DB_NAME) as db:
        try:
            user = _find(db, args.user)
        except LookupError as e:
            print(e)
            return 1
        if user is None:
            print("user not found")
            return 1
        name, user_id = user.name, user.id
        try:
            delete_own_account(db, user, removed_by_admin=True)
        except HTTPException as e:
            print(f"cannot delete {name}: {e.detail}")
            return 1
        record(db, None, "community.delete_user", "user", user_id)
        db.commit()
        print(f"{name} was deleted")
    return 0
