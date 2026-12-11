"""Secret stores: Vault KV v2 and AWS Secrets Manager lookups, and where they plug in."""

import datetime as dt
import json
from types import SimpleNamespace

import httpx
import pytest

from tenant.services import credential_secrets
from tenant.services.credential_secrets import (
    SecretLookupError,
    has_source,
    secret_value,
    sigv4_headers,
)

pytestmark = pytest.mark.unit


def _plain(value: str) -> str:
    return value.removeprefix("enc:")


def _store(kind, **fields):
    base = {"name": "store", "type": kind, "url": "", "username": "", "password": "", "token": ""}
    return SimpleNamespace(**{**base, "inputs": {}, **fields})


def _credential(store, field="password", path="app/db", key="password", version=""):
    source = SimpleNamespace(field=field, source=store, path=path, key=key, version=version)
    return SimpleNamespace(name="web-ssh", password="", input_sources=[source])


@pytest.fixture
def transport(monkeypatch):
    """Route the stores' requests to a handler the test sets."""
    seen: list[httpx.Request] = []
    state = {"handler": None}

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return state["handler"](request)

    monkeypatch.setattr(credential_secrets, "public_transport", lambda: httpx.MockTransport(handle))
    return state, seen


def test_sigv4_matches_the_aws_test_suite():
    headers = sigv4_headers(
        access_key="AKIDEXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        service="service",
        host="example.amazonaws.com",
        method="GET",
        path="/",
        body=b"",
        headers={},
        now=dt.datetime(2015, 8, 30, 12, 36, 0),
    )
    assert headers["Authorization"].endswith(
        "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"
    )


def test_vault_token_reads_kv_v2_with_namespace(transport):
    state, seen = transport
    state["handler"] = lambda r: httpx.Response(200, json={"data": {"data": {"password": "pw!"}}})
    store = _store(
        "hashicorp_vault",
        url="https://vault.example.com",
        token="enc:t0ken",
        inputs={"namespace": "team-a", "kv_mount": "kv"},
    )
    credential = _credential(store, version="3")

    assert secret_value(credential, "password", _plain) == "pw!"
    request = seen[0]
    assert request.url.path == "/v1/kv/data/app/db"
    assert request.url.params["version"] == "3"
    assert request.headers["x-vault-token"] == "t0ken"
    assert request.headers["x-vault-namespace"] == "team-a"
    # Asked once, however many hosts use the credential.
    secret_value(credential, "password", _plain)
    assert len(seen) == 1


def test_vault_approle_logs_in_first(transport):
    state, seen = transport

    def handler(request):
        if request.url.path == "/v1/auth/approle/login":
            assert json.loads(request.content) == {"role_id": "role", "secret_id": "sid"}
            return httpx.Response(200, json={"auth": {"client_token": "from-login"}})
        assert request.headers["x-vault-token"] == "from-login"
        return httpx.Response(200, json={"data": {"data": {"password": "pw"}}})

    state["handler"] = handler
    store = _store(
        "hashicorp_vault", url="https://vault.example.com", username="role", password="enc:sid"
    )
    assert secret_value(_credential(store), "password", _plain) == "pw"
    assert [r.url.path for r in seen] == ["/v1/auth/approle/login", "/v1/secret/data/app/db"]


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(404), "no secret at that path"),
        (httpx.Response(200, json={"data": {"data": {"other": "x"}}}), "no key 'password'"),
        (httpx.Response(403), "HTTP 403"),
    ],
)
def test_vault_failures_name_the_field_never_a_value(transport, response, message):
    state, _ = transport
    state["handler"] = lambda r: response
    store = _store("hashicorp_vault", url="https://vault.example.com", token="enc:t0ken")

    with pytest.raises(SecretLookupError) as e:
        secret_value(_credential(store), "password", _plain)
    assert message in str(e.value)
    assert "web-ssh" in str(e.value) and "password" in str(e.value)
    assert "t0ken" not in str(e.value)


def test_vault_needs_https():
    store = _store("hashicorp_vault", url="http://vault.internal", token="enc:t")
    with pytest.raises(SecretLookupError, match="https"):
        secret_value(_credential(store), "password", _plain)


def test_aws_reads_a_json_secret_key(transport):
    state, seen = transport
    state["handler"] = lambda r: httpx.Response(
        200, json={"SecretString": json.dumps({"password": "aws-pw", "user": "u"})}
    )
    store = _store(
        "aws_secrets_manager",
        username="AKID",
        password="enc:secret",
        inputs={"region": "eu-west-3"},
    )

    assert secret_value(_credential(store, path="prod/db"), "password", _plain) == "aws-pw"
    request = seen[0]
    assert request.url.host == "secretsmanager.eu-west-3.amazonaws.com"
    assert request.headers["x-amz-target"] == "secretsmanager.GetSecretValue"
    assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKID/")
    assert json.loads(request.content) == {"SecretId": "prod/db"}


def test_aws_error_type_is_reported(transport):
    state, _ = transport
    state["handler"] = lambda r: httpx.Response(
        400, json={"__type": "com.amazonaws#ResourceNotFoundException"}
    )
    store = _store(
        "aws_secrets_manager", username="AKID", password="enc:s", inputs={"region": "eu-west-3"}
    )
    with pytest.raises(SecretLookupError, match="ResourceNotFoundException"):
        secret_value(_credential(store), "password", _plain)


def test_a_field_without_a_source_is_decrypted_as_stored():
    credential = SimpleNamespace(name="c", password="enc:stored", input_sources=[])
    assert secret_value(credential, "password", _plain) == "stored"
    assert not has_source(credential, "password")
    assert secret_value(credential, "token", _plain) == ""


def test_preflight_turns_a_failed_lookup_into_a_502(monkeypatch):
    from tenant.services import run_preflight

    def broken(*_args, **_kwargs):
        raise SecretLookupError("Secret lookup failed (credential 'x', field password)")

    monkeypatch.setattr(run_preflight, "build_inventory_artifacts", broken)
    play = SimpleNamespace(inventory=object(), vault_credentials=[], project=None)

    with pytest.raises(run_preflight.PreflightError) as e:
        run_preflight.run_preflight(play, "tenant-a", "key", "job-1", None)
    assert e.value.status_code == 502
