"""
Email service using the Resend API.

Controlled by environment variables:
  RESEND_ENABLED      — set to "true" to actually send emails (default: false)
  RESEND_API_KEY      — Resend API key (required when RESEND_ENABLED=true)
  RESEND_FROM_EMAIL   — sender address (default: noreply@yourdomain.com)

When RESEND_ENABLED is false the service logs the email content instead of
sending it, making local development friction-free.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape

from shared.env import is_community
from shared.observability.logging import get_logger
from shared.web.http import frontend_url

logger = get_logger(__name__)

_TEMPLATES_DIR = Path(__file__).parent / "templates"
_jinja_env = Environment(  # nosemgrep: python.flask.security.xss.audit.direct-use-of-jinja2.direct-use-of-jinja2 -- autoescape=select_autoescape(['html']) is set below
    loader=FileSystemLoader(str(_TEMPLATES_DIR)),
    autoescape=select_autoescape(["html"]),
)


def _is_enabled() -> bool:
    return os.getenv("RESEND_ENABLED", "false").lower() in ("1", "true", "yes")


def _api_key() -> str:
    return os.getenv("RESEND_API_KEY", "")


def _from_email() -> str:
    return os.getenv("RESEND_FROM_EMAIL", "noreply@yourdomain.com")


def _frontend_url() -> str:
    return frontend_url()


def _base_context() -> dict[str, Any]:
    """Values the layout needs on every email (logo, footer links)."""
    frontend_url = _frontend_url()
    return {
        "app_name": "Tauto",
        "frontend_url": frontend_url,
        "frontend_host": urlparse(frontend_url).netloc,
        # Served by the front (apps/tauto-app/public); PNG because Gmail drops SVG.
        "asset_url": f"{frontend_url}/assets/images/email",
        "support_contact": os.getenv("SUPPORT_EMAIL", ""),
        "legal_entity": os.getenv("LEGAL_ENTITY", ""),
        "legal_address": os.getenv("LEGAL_ADDRESS", ""),
    }


def render_template(template_name: str, context: dict[str, Any]) -> str:
    """Render a Jinja2 email template and return the HTML string."""
    template = _jinja_env.get_template(template_name)
    return template.render(**{**_base_context(), **context})  # nosemgrep: python.flask.security.xss.audit.direct-use-of-jinja2.direct-use-of-jinja2 -- _jinja_env sets select_autoescape(['html'])  # fmt: skip


def send_email(
    *,
    to: str | list[str],
    subject: str,
    html: str,
    from_email: str | None = None,
    attachments: list[dict[str, str]] | None = None,
) -> bool:
    """
    Send an email via Resend.

    Returns True on success, False on failure.
    When RESEND_ENABLED is false, logs the payload and returns True.
    """
    recipients = [to] if isinstance(to, str) else to
    if is_community():
        logger.info("email.suppressed_community", subject=subject)
        return False
    sender = from_email or _from_email()

    if not _is_enabled():
        logger.info(
            "service.email_sending_disabled_false_would",
            to=recipients,
            subject=subject,
            sender=sender,
        )
        return True

    api_key = _api_key()
    if not api_key:
        logger.error("RESEND_ENABLED=true but RESEND_API_KEY is not set — cannot send email")
        return False

    try:
        import resend

        resend.api_key = api_key
        params: dict[str, Any] = {
            "from": sender,
            "to": recipients,
            "subject": subject,
            "html": html,
        }
        if attachments:
            params["attachments"] = attachments
        resend.Emails.send(cast("resend.Emails.SendParams", params))
        logger.info("service.email_sent_via_resend", to=recipients, subject=subject)
        return True
    except Exception as exc:
        logger.error("service.failed_send_email_via_resend", error=exc)
        return False


def send_otp_login_email(*, to: str, code: str, app_name: str = "Tauto") -> bool:
    """Send a login OTP email."""
    html = render_template(
        "otp_login.html",
        {
            "code": code,
            "app_name": app_name,
            "ttl_minutes": int(os.getenv("OTP_TTL_SECONDS", "600")) // 60,
        },
    )
    return send_email(to=to, subject=f"{code} is your {app_name} sign-in code", html=html)


def send_otp_verify_email(*, to: str, code: str, app_name: str = "Tauto") -> bool:
    """Send the code that confirms a new account's email address."""
    html = render_template(
        "otp_verify_email.html",
        {
            "code": code,
            "app_name": app_name,
            "ttl_minutes": int(os.getenv("OTP_TTL_SECONDS", "600")) // 60,
        },
    )
    return send_email(to=to, subject=f"{code} is your {app_name} verification code", html=html)


def send_otp_password_change_email(*, to: str, code: str, app_name: str = "Tauto") -> bool:
    """Send a password-change OTP email."""
    html = render_template(
        "otp_password_change.html",
        {
            "code": code,
            "app_name": app_name,
            "ttl_minutes": int(os.getenv("OTP_TTL_SECONDS", "600")) // 60,
        },
    )
    return send_email(to=to, subject=f"Your {app_name} password change code", html=html)


def send_otp_email_change_email(*, to: str, code: str, app_name: str = "Tauto") -> bool:
    """Send an email-change OTP to the *new* address."""
    html = render_template(
        "otp_email_change.html",
        {
            "code": code,
            "app_name": app_name,
            "ttl_minutes": int(os.getenv("OTP_TTL_SECONDS", "600")) // 60,
        },
    )
    return send_email(to=to, subject=f"Confirm your new {app_name} email address", html=html)


def send_namespace_closed_email(
    *,
    to: str,
    namespace: str,
    purge_date: str,
    restore_url: str,
    app_name: str = "Tauto",
) -> bool:
    """Tell the namespace owner it was closed, and how to get it back.

    Sent once, when billing finishes closing the account — not when the last
    member leaves — so the message can state truthfully that the final invoice
    is settled.
    """
    html = render_template(
        "namespace_closed.html",
        {
            "namespace": namespace,
            "purge_date": purge_date,
            "restore_url": restore_url,
            "to_email": to,
            "app_name": app_name,
        },
    )
    return send_email(to=to, subject=f"{namespace} has been closed", html=html)


def send_scim_seat_email(
    *, to: str, namespace: str, frontend_url: str, app_name: str = "Tauto"
) -> bool:
    """Tell an address its IdP gave it a seat in *namespace*.

    The same text whether or not a Tauto account exists for it: a SCIM push must
    not reveal that to the namespace admin, even indirectly.
    """
    html = render_template(
        "scim_seat.html",
        {
            "namespace": namespace,
            # The SSO gate, not the workspace: the address is no member yet,
            # and passing the gate is what turns the seat into membership.
            "open_url": f"{frontend_url}/authentication/sso?namespace={quote(namespace)}",
            "app_name": app_name,
        },
    )
    return send_email(to=to, subject=f"You have a seat in {namespace}", html=html)


def send_billing_disabled_email(
    *, to: str, namespace: str, requested_on: str, app_name: str = "Tauto"
) -> bool:
    """Confirm an online termination with its date and effects — required for
    consumers by C. conso L215-1-1 ("résiliation en trois clics")."""
    html = render_template(
        "billing_disabled.html",
        {"namespace": namespace, "requested_on": requested_on, "app_name": app_name},
    )
    return send_email(to=to, subject=f"Billing disabled for {namespace}", html=html)


def send_email_changed_notification(*, to: str, new_email: str, app_name: str = "Tauto") -> bool:
    """Notify the *old* address that the account email has been changed."""
    html = render_template(
        "notification_email_changed.html",
        {"new_email": new_email, "app_name": app_name},
    )
    return send_email(to=to, subject=f"Your {app_name} email address has been updated", html=html)


def send_namespace_administration_transferred_email(
    *,
    to: str,
    namespace: str,
    previous_admin: str,
    app_name: str = "Tauto",
) -> bool:
    """Tell a member they now administer *namespace*.

    Sent when the last member holding role-management access deletes their
    account. Deleting an account is a right and is never blocked, so the
    namespace hands administration to someone rather than becoming
    unmanageable — this is the notice to whoever that turned out to be.
    """
    html = render_template(
        "namespace_administration_transferred.html",
        {
            "namespace": namespace,
            "previous_admin": previous_admin,
            "to_email": to,
            "app_name": app_name,
        },
    )
    return send_email(
        to=to,
        subject=f"You now administer {namespace}",
        html=html,
    )
