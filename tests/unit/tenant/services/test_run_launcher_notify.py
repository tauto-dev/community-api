"""The person who started a run gets an email when their preferences ask for it."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from shared.models.NamespaceUser import NamespaceUser
from shared.models.User import User
from tenant.services import run_launcher_notify
from tenant.services.run_launcher_notify import launcher_email, launcher_name

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("run_by", "expected"),
    [
        ("ada", "ada"),
        ("ada (API token)", "ada"),
        ("schedule:nightly", None),
        ("system", None),
        ("", None),
    ],
)
def test_launcher_name(run_by, expected):
    assert launcher_name(run_by) == expected


@pytest.fixture
def ada(root_db, tenant_db, monkeypatch):
    user = User(name="ada", email="ada@example.com", email_verified=True)
    root_db.add(user)
    root_db.commit()
    tenant_db.add(NamespaceUser(name="ada", user_id=user.id))
    tenant_db.commit()

    @contextmanager
    def root_scope(_name):
        yield root_db

    monkeypatch.setattr(run_launcher_notify, "session_scope", root_scope)
    return user


def _run(status, run_by="ada"):
    return SimpleNamespace(status=status, runnedBy=run_by, name="r1")


def test_emails_the_launcher_for_an_outcome_they_chose(ada, root_db, tenant_db):
    ada.ui_preferences = {"notifyMyRuns": ["failed"]}
    root_db.commit()

    assert launcher_email(tenant_db, _run("failed")) == "ada@example.com"
    assert launcher_email(tenant_db, _run("succeeded")) is None


def test_nobody_is_emailed_without_a_preference_or_for_a_schedule(ada, root_db, tenant_db):
    assert launcher_email(tenant_db, _run("failed")) is None

    ada.ui_preferences = {"notifyMyRuns": ["failed"]}
    root_db.commit()
    assert launcher_email(tenant_db, _run("failed", run_by="schedule:nightly")) is None
