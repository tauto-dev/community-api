"""Social sign-in providers: only an email the provider vouches for is returned."""

import time

import pytest
from authlib.oidc.core import CodeIDToken
from joserfc.errors import InvalidClaimError

from shared.security import social_oauth as so

pytestmark = pytest.mark.unit

WORK_TID = "72f988bf-86f1-41af-91ab-2d7cd011db47"


class _Resp:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


class _GitHub:
    def __init__(self, user, emails):
        self.routes = {"user": user, "user/emails": emails}

    async def get(self, path, token=None):
        assert token is not None
        return _Resp(self.routes[path])


async def _ms(claims):
    return await so.verified_identity("microsoft", None, {"userinfo": claims})


async def test_microsoft_personal_account_email_is_trusted():
    claims = {"tid": so.MSA_TENANT_ID, "email": "me@example.com", "name": "Me", "sub": "s1"}
    assert await _ms(claims) == ("me@example.com", "Me", "s1")


async def test_microsoft_work_account_needs_domain_ownership():
    claims = {"tid": WORK_TID, "email": "ceo@victim.com", "name": "X", "sub": "s2"}
    assert (await _ms(claims))[0] is None
    assert (await _ms(claims | {"xms_edov": True}))[0] == "ceo@victim.com"
    assert (await _ms(claims | {"xms_edov": False}))[0] is None


async def test_google_needs_email_verified():
    token = {"userinfo": {"email": "a@x.io", "email_verified": False, "sub": "g"}}
    assert (await so.verified_identity("google", None, token))[0] is None
    token["userinfo"]["email_verified"] = True
    assert await so.verified_identity("google", None, token) == ("a@x.io", "a", "g")


async def test_explicit_claims_win_over_token_userinfo():
    claims = {"email": "b@x.io", "email_verified": True, "sub": "g2", "name": "B"}
    assert await so.verified_identity("google", None, {}, claims) == ("b@x.io", "B", "g2")


async def test_github_uses_profile_email_only_when_verified():
    emails = [
        {"email": "pub@x.io", "primary": False, "verified": False},
        {"email": "main@x.io", "primary": True, "verified": True},
    ]
    gh = _GitHub({"email": "pub@x.io", "login": "octo", "id": 9}, emails)
    token = {"access_token": "t"}
    assert await so.verified_identity("github", gh, token) == ("main@x.io", "octo", "9")

    emails[0]["verified"] = True
    assert (await so.verified_identity("github", gh, token))[0] == "pub@x.io"


async def test_github_without_verified_email_is_refused():
    gh = _GitHub({"email": None, "login": "o", "id": 1}, [{"email": "a@x.io", "primary": True}])
    assert (await so.verified_identity("github", gh, {"access_token": "t"}))[0] is None


async def test_unknown_provider_has_no_identity():
    assert await so.verified_identity("gitlab", None, {}) == (None, None, "")


def _validate_iss(iss, tid):
    now = int(time.time())
    payload = {"iss": iss, "tid": tid, "sub": "s", "aud": "app", "iat": now, "exp": now + 60}
    CodeIDToken(payload, {}, so.claims_options("microsoft"), {"client_id": "app"}).validate()


def test_microsoft_issuer_must_match_the_token_tenant(monkeypatch):
    monkeypatch.delenv("OAUTH_MICROSOFT_TENANT", raising=False)
    _validate_iss(f"https://login.microsoftonline.com/{WORK_TID}/v2.0", WORK_TID)
    with pytest.raises(InvalidClaimError):
        _validate_iss(f"https://login.microsoftonline.com/{so.MSA_TENANT_ID}/v2.0", WORK_TID)
    with pytest.raises(InvalidClaimError):
        _validate_iss("https://evil.example/v2.0", WORK_TID)


@pytest.mark.cloud_only
def test_single_tenant_keeps_authlib_default_issuer_check(monkeypatch):
    monkeypatch.setenv("OAUTH_MICROSOFT_TENANT", WORK_TID)
    assert so.claims_options("microsoft") is None
    assert WORK_TID in so.specs()["microsoft"][1]["server_metadata_url"]
    assert so.claims_options("google") is None


def test_credentials_fall_back_through_prefixes(monkeypatch):
    monkeypatch.delenv("ADMIN_OAUTH_MICROSOFT_CLIENT_ID", raising=False)
    monkeypatch.setenv("OAUTH_MICROSOFT_CLIENT_ID", "id")
    monkeypatch.setenv("OAUTH_MICROSOFT_CLIENT_SECRET", "secret")
    assert so.credentials("microsoft", ("ADMIN_OAUTH", "OAUTH")) == ("id", "secret")
    monkeypatch.setenv("OAUTH_MICROSOFT_CLIENT_SECRET", " ")
    assert so.credentials("microsoft") is None
