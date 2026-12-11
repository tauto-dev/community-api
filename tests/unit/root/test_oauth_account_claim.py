"""Pre-hijack: an account registered with someone else's email, never verified,
is taken back by the real owner when they sign in with Google/GitHub."""

import pytest

from root.services.oauth_users import find_or_create_user
from shared.models.User import User

pytestmark = pytest.mark.unit


@pytest.mark.cloud_only
def test_unverified_account_loses_the_registrants_password_and_sessions(root_db):
    squatter = User(
        name="squatter",
        email="victim@corp.com",
        password="attacker-hash",
        email_verified=False,
        token_version=0,
    )
    root_db.add(squatter)
    root_db.commit()

    user, is_new = find_or_create_user(root_db, "victim@corp.com", "Victim", "google", "g-1")

    assert (user.id, is_new) == (squatter.id, False)
    assert user.password is None
    assert user.email_verified is True
    assert user.token_version == 1


@pytest.mark.cloud_only
def test_verified_account_keeps_its_password(root_db, sample_user):
    password = sample_user.password

    user, _ = find_or_create_user(root_db, sample_user.email, "Test", "google", "g-2")

    assert user.password == password
    assert user.token_version == 0


@pytest.mark.cloud_only
def test_idp_email_case_does_not_create_a_second_account(root_db):
    root_db.add(User(name="legacy", email="Mixed@Corp.com", password="h", email_verified=True))
    root_db.commit()

    user, is_new = find_or_create_user(root_db, " MIXED@corp.COM ", "Mixed", "google", "g-3")

    assert (user.name, is_new) == ("legacy", False)
    assert root_db.query(User).count() == 1


@pytest.mark.cloud_only
def test_new_idp_account_is_stored_lowercase(root_db):
    user, is_new = find_or_create_user(root_db, "New.Person@Corp.COM", "New", "google", "g-4")

    assert is_new and user.email == "new.person@corp.com"


@pytest.mark.cloud_only
def test_mixed_case_pair_keeps_each_login_on_its_own_account(root_db):
    """Bob@x (OAuth, created when emails were not lowercased) and bob@x (password)."""
    oauth = User(name="b1", email="Bob@x.com", oauth_provider="google", email_verified=True)
    pw = User(name="b2", email="bob@x.com", password="h", email_verified=False)
    root_db.add_all([oauth, pw])
    root_db.commit()

    user, is_new = find_or_create_user(root_db, "Bob@x.com", "Bob", "google", "g-9")

    assert (user.id, is_new) == (oauth.id, False)
    root_db.refresh(pw)
    assert pw.password == "h" and pw.token_version == 0  # nothing wiped


@pytest.mark.cloud_only
def test_provider_subject_wins_over_email(root_db):
    linked = User(
        name="l",
        email="old@x.com",
        oauth_provider="google",
        oauth_provider_sub="g-1",
        email_verified=True,
    )
    other = User(name="o", email="new@x.com", password="h", email_verified=True)
    root_db.add_all([linked, other])
    root_db.commit()

    user, _ = find_or_create_user(root_db, "new@x.com", "N", "google", "g-1")

    assert user.id == linked.id


@pytest.mark.cloud_only
def test_ambiguous_or_unverified_case_insensitive_match_is_not_used(root_db):
    root_db.add_all(
        [
            User(name="a", email="Amb@x.com", password="h", email_verified=True),
            User(name="b", email="AMB@x.com", password="h", email_verified=True),
            User(name="c", email="Unv@x.com", password="h", email_verified=False),
        ]
    )
    root_db.commit()

    from fastapi import HTTPException

    for sub, email in (("g-5", "amb@x.com"), ("g-6", "unv@x.com")):
        try:
            user, is_new = find_or_create_user(root_db, email, "N", "google", sub)
        except HTTPException:
            continue  # the conflict path
        assert is_new
        assert user.email == email
    unv = root_db.query(User).filter_by(name="c").one()
    assert unv.password == "h" and unv.token_version == 0
