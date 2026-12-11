"""Only the root API can mint user tokens; the others hold just the public key."""

import secrets

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from shared.security import auth
from shared.security.jwt import create_jwt_token, decode_token

pytestmark = pytest.mark.unit

SECRET = secrets.token_urlsafe(32)  # generated: no secret literal in the tests


@pytest.fixture
def keys(monkeypatch):
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    monkeypatch.setenv("JWT_PRIVATE_KEY", private_pem.replace("\n", "\\n"))  # one-line env form
    monkeypatch.setenv("JWT_PUBLIC_KEY", public_pem)
    return private_pem, public_pem


def test_tokens_are_signed_with_the_private_key_and_verify_with_the_public_one(keys):
    token, _ = create_jwt_token(7, SECRET)

    assert pyjwt.get_unverified_header(token)["alg"] == "EdDSA"
    assert decode_token(token, SECRET)["id"] == 7


def test_a_token_forged_with_a_leaked_secret_key_is_refused(keys):
    forged = pyjwt.encode({"id": 1, "jti": "x"}, SECRET, "HS256")

    with pytest.raises(pyjwt.InvalidTokenError):
        decode_token(forged, SECRET)


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_ENV", "production")
    exits = []
    monkeypatch.setattr(auth.os, "_exit", lambda code: exits.append(code))
    return exits


def test_a_verifying_app_holding_the_signing_key_refuses_to_start(keys, production):
    auth.configure_auth(SECRET, SECRET, tokens="verify")

    assert production == [1]


def test_the_root_api_needs_the_signing_key(production, monkeypatch):
    monkeypatch.setenv("JWT_PUBLIC_KEY", "pub")
    monkeypatch.delenv("JWT_PRIVATE_KEY", raising=False)

    auth.configure_auth(SECRET, SECRET, tokens="sign")

    assert production == [1]


def test_a_correct_split_starts(keys, production, monkeypatch):
    auth.configure_auth(SECRET, SECRET, tokens="sign")
    monkeypatch.delenv("JWT_PRIVATE_KEY")
    auth.configure_auth(SECRET, SECRET, tokens="verify")
    auth.configure_auth("", SECRET, tokens="none")

    assert production == []
