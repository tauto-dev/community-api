import re
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared.email import service as email_service
from shared.email.preview import SAMPLES

_EMOJI = re.compile("[\U0001f300-\U0001faff☀-➿]")


@pytest.mark.unit
class TestRenderTemplate:
    def test_render_template_renders_context_into_html(self):
        html = email_service.render_template(
            "otp_login.html",
            {"code": "123456", "app_name": "Tauto", "ttl_minutes": 10},
        )

        assert "123456 is your Tauto sign-in code" in html
        assert "Sign in to Tauto" in html
        assert "Expires in 10 minutes" in html
        assert "a sign-in code was requested for this address" in html

    @pytest.mark.parametrize("name", sorted(SAMPLES))
    def test_every_template_renders_client_safe_html(self, name):
        html = email_service.render_template(name, SAMPLES[name])

        # Gmail and Outlook drop inline SVG and flexbox; emoji render inconsistently.
        assert "<svg" not in html
        assert "display:flex" not in html.replace(" ", "")
        assert not _EMOJI.search(html)
        # The logo is a PNG on the front's public host (tests/conftest.py FRONTEND_URL).
        assert "http://localhost:3000/assets/images/email/tauto-email-lockup-light@2x.png" in html
        preheader = re.search(r"opacity:0; color:transparent;\">\s*([^&]+?)&#847;", html)
        assert preheader and preheader.group(1).strip()

    def test_user_values_are_escaped(self):
        html = email_service.render_template(
            "billing_disabled.html", {"namespace": "<script>x</script>", "requested_on": "today"}
        )

        assert "<script>x</script>" not in html
        assert "&lt;script&gt;x&lt;/script&gt;" in html


@pytest.mark.unit
class TestSendEmail:
    @pytest.mark.cloud_only
    def test_send_email_calls_resend_api(self, monkeypatch):
        send_mock = MagicMock()
        resend_module = SimpleNamespace(api_key=None, Emails=SimpleNamespace(send=send_mock))
        monkeypatch.setenv("RESEND_ENABLED", "true")
        monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
        monkeypatch.setenv("RESEND_FROM_EMAIL", "noreply@tauto.example")
        monkeypatch.setitem(sys.modules, "resend", resend_module)

        result = email_service.send_email(
            to="user@example.com",
            subject="Welcome",
            html="<p>Hello</p>",
        )

        assert result is True
        assert resend_module.api_key == "re_test_key"
        send_mock.assert_called_once_with(
            {
                "from": "noreply@tauto.example",
                "to": ["user@example.com"],
                "subject": "Welcome",
                "html": "<p>Hello</p>",
            }
        )


@pytest.mark.cloud_only
@pytest.mark.unit
def test_send_email_passes_attachments_to_resend(monkeypatch):
    send_mock = MagicMock()
    monkeypatch.setitem(
        sys.modules, "resend", SimpleNamespace(api_key=None, Emails=SimpleNamespace(send=send_mock))
    )
    monkeypatch.setenv("RESEND_ENABLED", "true")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")

    attachment = {"filename": "terms-en.pdf", "content": "JVBERg=="}
    assert email_service.send_email(
        to="a@example.com", subject="s", html="<p>x</p>", attachments=[attachment]
    )
    assert send_mock.call_args.args[0]["attachments"] == [attachment]
