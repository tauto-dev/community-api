"""Email the person who started a run, when their preferences ask for it.

The preference lives on the user (root database, ``ui_preferences
["notifyMyRuns"]``: the outcomes they want, set on their account page).
Scheduled runs have no person behind them and are left to the namespace's
notification targets.
"""

from __future__ import annotations

from shared.database import ROOT_DB_NAME
from shared.database.session import session_scope
from shared.observability.logging import get_logger

logger = get_logger(__name__)

_API_TOKEN_SUFFIX = " (API token)"


def launcher_name(run_by: str) -> str | None:
    """The namespace member behind ``Run.runnedBy``, or None for a schedule or the system."""
    name = (run_by or "").removesuffix(_API_TOKEN_SUFFIX).strip()
    if not name or name == "system" or name.startswith("schedule:"):
        return None
    return name


def launcher_email(tenant_session, run) -> str | None:
    """The launcher's email when they asked to hear about this outcome, else None."""
    from shared.models.NamespaceUser import NamespaceUser
    from shared.models.User import User

    name = launcher_name(run.runnedBy)
    if name is None:
        return None
    member = tenant_session.query(NamespaceUser).filter_by(name=name).first()
    if member is None or member.user_id is None:
        return None
    with session_scope(ROOT_DB_NAME) as root:
        user = root.get(User, member.user_id)
        if user is None or not user.email or user.disabled_at is not None:
            return None
        wanted = (user.ui_preferences or {}).get("notifyMyRuns") or []
        return user.email if run.status in wanted else None


def notify_launcher(tenant_session, run, event: dict) -> None:
    """Send the personal email; log, never raise (one email must not stop the rest)."""
    from shared.email.service import render_template, send_email

    try:
        email = launcher_email(tenant_session, run)
        if email is None:
            return
        info = event["run"]
        html = render_template(
            "run_finished.html",
            {
                "status": info["status"],
                "play": info["play"],
                "namespace": event["namespace"],
                "run_name": info["name"],
                "run_url": info["url"],
                "reason": info["termination_reason"],
                "personal": True,
            },
        )
        if not send_email(to=[email], subject=f"Run {info['status']}: {info['play']}", html=html):
            raise RuntimeError("email provider refused the message")
        logger.info("notification.launcher_sent", namespace=event["namespace"], run=info["name"])
    except Exception as e:  # noqa: BLE001 — logged; the targets are already done
        logger.warning(
            "notification.launcher_failed",
            namespace=event["namespace"],
            run=getattr(run, "name", "?"),
            error=str(e),
        )
