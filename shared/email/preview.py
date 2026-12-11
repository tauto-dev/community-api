"""Render every email template with sample data, for a browser check.

    uv run python -m shared.email.preview <out_dir>

Writes one HTML file per template plus an index.html linking them. The logo
loads from FRONTEND_URL, so run the front locally to see it.
"""

from __future__ import annotations

import sys
from pathlib import Path

from shared.email.service import render_template

_NS = "acme-prod"

SAMPLES: dict[str, dict] = {
    "otp_login.html": {"code": "482913", "ttl_minutes": 10},
    "otp_password_change.html": {"code": "482913", "ttl_minutes": 10},
    "otp_verify_email.html": {"code": "482913", "ttl_minutes": 10},
    "otp_email_change.html": {"code": "482913", "ttl_minutes": 10},
    "notification_email_changed.html": {"new_email": "ada@example.com"},
    "namespace_administration_transferred.html": {
        "namespace": _NS,
        "previous_admin": "grace",
        "to_email": "ada@example.com",
    },
    "namespace_closed.html": {
        "namespace": _NS,
        "purge_date": "1 December 2026",
        "restore_url": "http://localhost:3000/restore?token=sample",
        "to_email": "ada@example.com",
    },
    "scim_seat.html": {
        "namespace": _NS,
        "open_url": f"http://localhost:3000/authentication/sso?namespace={_NS}",
    },
    "order_confirmation.html": {
        "namespace": _NS,
        "ordered_on": "1 November 2026",
        "terms_url": "http://localhost:3000/legal/terms",
        "billing_url": f"http://localhost:3000/core/{_NS}/billing",
        "free_minutes": 60,
        "free_days": 30,
        "legal_entity": "Tauto",
        "legal_address": "",
        "support_email": "support@example.com",
    },
    "billing_disabled.html": {"namespace": _NS, "requested_on": "1 November 2026"},
    "free_plan_ended.html": {
        "namespace": _NS,
        "billing_url": f"http://localhost:3000/core/{_NS}/billing",
    },
    "run_finished.html": {
        "status": "failed",
        "play": "deploy-web",
        "namespace": _NS,
        "run_name": "deploy-web-20261102-101500",
        "run_url": "https://app.tauto.example/core/acme/runs/get/deploy-web-20261102-101500",
        "reason": "",
        "target": "ops-email",
    },
}


def main(out_dir: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, context in SAMPLES.items():
        (out / name).write_text(render_template(name, context), encoding="utf-8")
    links = "".join(f'<li><a href="{name}">{name}</a></li>' for name in SAMPLES)
    (out / "index.html").write_text(f"<ul>{links}</ul>", encoding="utf-8")
    print(f"{len(SAMPLES)} emails written to {out}")  # noqa: T201 - CLI output


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "email-preview")
