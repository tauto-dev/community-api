"""
Email package — Resend-backed email service and Jinja2 HTML templates.
"""

from shared.email.service import (
    render_template,
    send_email,
    send_email_changed_notification,
    send_otp_email_change_email,
    send_otp_login_email,
    send_otp_password_change_email,
)

__all__ = [
    "render_template",
    "send_email",
    "send_email_changed_notification",
    "send_otp_email_change_email",
    "send_otp_login_email",
    "send_otp_password_change_email",
]
