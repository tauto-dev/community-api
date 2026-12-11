"""Credentials write paths: secrets are encrypted at rest, masks never overwrite."""

import pytest
from cryptography.fernet import Fernet

from tenant.models.Credential import Credential, CredentialType
from tenant.routes.v1 import credentials_mutations
from tenant.schemas.credentials import MASKED_VALUE

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"
KEY = Fernet.generate_key()


@pytest.fixture
def client(route_client, tenant_db, monkeypatch):
    # The test session names no namespace, so secrets use the master key.
    monkeypatch.setenv("FERNET_SECRET_KEY", KEY.decode())
    cipher = Fernet(KEY)
    tenant_db.add(
        Credential(
            name="ssh",
            type=CredentialType.SERVER,
            password=cipher.encrypt(b"old-pw").decode(),
            key=cipher.encrypt(b"old-key").decode(),
        )
    )
    tenant_db.flush()
    client = route_client(credentials_mutations)
    return client


def _cred(tenant_db, name):
    tenant_db.expire_all()
    return tenant_db.query(Credential).filter_by(name=name).first()


def _plain(value):
    return Fernet(KEY).decrypt(value.encode()).decode()


def test_create_server_encrypts_secrets(client, tenant_db):
    resp = client.post(
        f"/api/v1/credentials{NS}",
        data={
            "name": "new",
            "type": "server",
            "username": "deploy",
            "password": "pw",
            "token": "t",
        },
    )

    assert resp.status_code == 201, resp.text
    cred = _cred(tenant_db, "new")
    assert cred.password != "pw" and _plain(cred.password) == "pw"
    assert cred.token == ""  # git-only field ignored for server credentials
    assert (cred.username, cred.createdBy) == ("deploy", "bob")


def test_create_git_stores_only_token(client, tenant_db):
    resp = client.post(
        f"/api/v1/credentials{NS}", data={"name": "g", "type": "git", "token": "t", "password": "p"}
    )

    assert resp.status_code == 201, resp.text
    cred = _cred(tenant_db, "g")
    assert _plain(cred.token) == "t"
    assert cred.password == ""


def test_galaxy_keeps_its_sso_token_url_other_types_drop_it(client, tenant_db):
    sso = "https://sso.example.com/token"
    resp = client.post(
        f"/api/v1/credentials{NS}",
        data={"name": "hub", "type": "galaxy", "url": "https://hub.example.com/", "auth_url": sso},
    )
    assert resp.status_code == 201, resp.text
    assert _cred(tenant_db, "hub").auth_url == sso

    resp = client.post(f"/api/v1/credentials/ssh{NS}", data={"auth_url": sso})
    assert resp.status_code == 201, resp.text
    assert _cred(tenant_db, "ssh").auth_url == ""


@pytest.mark.parametrize(
    ("data", "code"),
    [({"name": "x", "type": "bogus"}, 422), ({"name": "ssh"}, 409), ({"name": ""}, 422)],
)
def test_create_rejects(client, data, code):
    assert client.post(f"/api/v1/credentials{NS}", data=data).status_code == code


def test_create_failure_hides_exception_text(client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("psycopg: password=s3cr3t")

    monkeypatch.setattr("tenant.services.credential_service.record_version", boom)

    resp = client.post(f"/api/v1/credentials{NS}", data={"name": "new"})

    assert resp.status_code == 500
    assert "s3cr3t" not in resp.text


def test_update_masked_value_keeps_secret(client, tenant_db):
    resp = client.post(
        f"/api/v1/credentials/ssh{NS}",
        data={"password": MASKED_VALUE, "key": "new-key", "description": "d"},
    )

    assert resp.status_code == 201, resp.text
    cred = _cred(tenant_db, "ssh")
    assert _plain(cred.password) == "old-pw"
    assert _plain(cred.key) == "new-key"
    assert (cred.description, cred.updatedBy) == ("d", "bob")


def test_update_type_change_clears_old_fields(client, tenant_db):
    resp = client.post(f"/api/v1/credentials/ssh{NS}", data={"type": "git", "token": "tok"})

    assert resp.status_code == 201, resp.text
    cred = _cred(tenant_db, "ssh")
    assert cred.type == CredentialType.GIT
    assert (cred.password, cred.key) == ("", "")
    assert _plain(cred.token) == "tok"


def test_update_rejects(client, tenant_db):
    tenant_db.add(Credential(name="other"))
    tenant_db.flush()

    assert client.post(f"/api/v1/credentials/missing{NS}", data={}).status_code == 404
    assert client.post(f"/api/v1/credentials/ssh{NS}", data={"name": "other"}).status_code == 409
    assert client.post(f"/api/v1/credentials/ssh{NS}", data={"type": "bogus"}).status_code == 422


def test_bulk_delete(client, tenant_db):
    resp = client.request(
        "DELETE", f"/api/v1/credentials/bulk{NS}", json={"names": ["ssh", "ghost"]}
    )

    assert resp.json() == {"deleted": ["ssh"], "errors": {"ghost": "Not found"}}
    assert _cred(tenant_db, "ssh") is None


def test_delete(client, tenant_db):
    assert client.delete(f"/api/v1/credentials/ssh{NS}").json() == {"message": "Credential deleted"}
    assert client.delete(f"/api/v1/credentials/ssh{NS}").status_code == 404


@pytest.mark.parametrize(
    "bad",
    [
        {"password": "p" * 128},
        {"token": "t" * 320},
        {"password": "é" * 64},  # 64 characters, 128 bytes
        {"token": "é" * 160},
        {"key": "k" * 16385},
        {"username": "u" * 65},
        {"type": "bogus"},
        {"auth_url": "http://sso.example.com/token"},
    ],
)
def test_create_refuses_invalid_form(client, bad):
    assert client.post(f"/api/v1/credentials{NS}", data={"name": "new", **bad}).status_code == 422


def test_longest_secrets_still_fit_their_columns(client, tenant_db):
    data = {
        "name": "big",
        "password": "p" * 127,
        "root_password": "r" * 127,
        "key": "k" * 3300,
    }  # a 4096-bit RSA key is about 3.2 KB

    assert client.post(f"/api/v1/credentials{NS}", data=data).status_code == 201


def test_longest_multibyte_secret_fits_its_column(client, tenant_db):
    """The bound is bytes: 63 "é" (126 bytes) plus one ASCII byte still fit."""
    data = {"name": "utf8", "password": "é" * 63 + "p"}

    assert client.post(f"/api/v1/credentials{NS}", data=data).status_code == 201


def test_cloud_credentials_keep_secrets_encrypted_and_settings_in_inputs(client, tenant_db):
    resp = client.post(
        f"/api/v1/credentials{NS}",
        data={
            "name": "az",
            "type": "azure",
            "username": "client-id",
            "password": "client-secret",
            "tenant": "tenant-id",
            "subscription": "sub-id",
            "host": "ignored-for-azure",
        },
    )
    assert resp.status_code == 201, resp.text
    cred = _cred(tenant_db, "az")
    assert _plain(cred.password) == "client-secret"
    assert cred.inputs == {"tenant": "tenant-id", "subscription": "sub-id"}

    resp = client.post(
        f"/api/v1/credentials{NS}",
        data={"name": "vc", "type": "vmware", "host": "vcenter.lan", "validate_certs": "false"},
    )
    assert resp.status_code == 201, resp.text
    assert _cred(tenant_db, "vc").inputs == {"host": "vcenter.lan", "validate_certs": False}


@pytest.mark.parametrize(
    "data",
    [
        {"name": "x", "type": "azure"},  # tenant required
        {"name": "x", "type": "vmware"},  # host required
        {"name": "x", "type": "gcp", "project": "bad project; rm"},
    ],
)
def test_cloud_credentials_refuse_missing_or_unsafe_settings(client, data):
    assert client.post(f"/api/v1/credentials{NS}", data=data).status_code == 422


def test_type_change_drops_cloud_inputs(client, tenant_db):
    client.post(f"/api/v1/credentials{NS}", data={"name": "g", "type": "gcp", "project": "p1"})
    resp = client.post(f"/api/v1/credentials/g{NS}", data={"type": "aws"})
    assert resp.status_code == 201, resp.text
    assert _cred(tenant_db, "g").inputs == {}


def _store(client):
    resp = client.post(
        f"/api/v1/credentials{NS}",
        data={
            "name": "vault-prod",
            "type": "hashicorp_vault",
            "url": "https://vault.example.com",
            "token": "hvs.x",
            "namespace": "team-a/ops",
        },
    )
    assert resp.status_code == 201, resp.text


def test_a_field_can_be_read_from_a_secret_store(client, tenant_db):
    _store(client)
    sources = '[{"field": "password", "source": "vault-prod", "path": "app/db", "key": "pw"}]'
    resp = client.post(
        f"/api/v1/credentials{NS}",
        data={"name": "db-ssh", "type": "server", "username": "deploy", "input_sources": sources},
    )
    assert resp.status_code == 201, resp.text

    credential = _cred(tenant_db, "db-ssh")
    assert [(s.field, s.source.name, s.path, s.key) for s in credential.input_sources] == [
        ("password", "vault-prod", "app/db", "pw")
    ]
    assert credential.password == ""
    assert _cred(tenant_db, "vault-prod").inputs == {"namespace": "team-a/ops"}

    # Leaving input_sources out of an update keeps them; "[]" clears them.
    client.post(f"/api/v1/credentials/db-ssh{NS}", data={"username": "deploy2"})
    assert len(_cred(tenant_db, "db-ssh").input_sources) == 1
    client.post(f"/api/v1/credentials/db-ssh{NS}", data={"username": "d", "input_sources": "[]"})
    tenant_db.expire_all()
    assert _cred(tenant_db, "db-ssh").input_sources == []


@pytest.mark.parametrize(
    "sources",
    [
        '[{"field": "token", "source": "vault-prod", "path": "p"}]',  # not a server field
        '[{"field": "password", "source": "nope", "path": "p"}]',
        '[{"field": "password", "source": "vault-prod", "path": ""}]',
        '[{"field": "password", "source": "db-git", "path": "p"}]',  # not a store
        "not json",
    ],
)
def test_bad_input_sources_are_refused(client, sources):
    _store(client)
    client.post(f"/api/v1/credentials{NS}", data={"name": "db-git", "type": "git", "token": "t"})
    resp = client.post(
        f"/api/v1/credentials{NS}",
        data={"name": "x", "type": "server", "input_sources": sources},
    )
    assert resp.status_code == 422


def test_a_store_cannot_read_from_another_store(client):
    _store(client)
    sources = '[{"field": "token", "source": "vault-prod", "path": "p"}]'
    resp = client.post(
        f"/api/v1/credentials{NS}",
        data={
            "name": "vault-2",
            "type": "hashicorp_vault",
            "url": "https://v2.example.com",
            "input_sources": sources,
        },
    )
    assert resp.status_code == 422


def test_the_test_route_reports_each_field_without_values(client, monkeypatch):
    from tenant.services import credential_secrets

    _store(client)
    sources = '[{"field": "password", "source": "vault-prod", "path": "app/db", "key": "pw"}]'
    client.post(
        f"/api/v1/credentials{NS}",
        data={"name": "db-ssh", "type": "server", "input_sources": sources},
    )

    def fail(source, decrypt, owner):
        raise credential_secrets.SecretLookupError(
            "Secret lookup failed (...): no secret at that path"
        )

    monkeypatch.setattr(credential_secrets, "lookup", fail)
    resp = client.post(f"/api/v1/credentials/db-ssh/test{NS}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == [
        {
            "field": "password",
            "ok": False,
            "error": "Secret lookup failed (...): no secret at that path",
        }
    ]


def test_a_store_in_use_cannot_be_deleted(client):
    _store(client)
    sources = '[{"field": "password", "source": "vault-prod", "path": "app/db"}]'
    client.post(
        f"/api/v1/credentials{NS}",
        data={"name": "db-ssh", "type": "server", "input_sources": sources},
    )
    resp = client.delete(f"/api/v1/credentials/vault-prod{NS}")
    assert resp.status_code == 409
    assert "db-ssh" in resp.json()["detail"]


def test_repointing_a_store_needs_its_secret_again(client, tenant_db):
    _store(client)
    moved = {"url": "https://attacker.example.com", "namespace": "team-a/ops"}

    resp = client.post(f"/api/v1/credentials/vault-prod{NS}", data=moved)
    assert resp.status_code == 422
    tenant_db.expire_all()
    assert _cred(tenant_db, "vault-prod").url == "https://vault.example.com"

    resp = client.post(f"/api/v1/credentials/vault-prod{NS}", data={**moved, "token": "hvs.new"})
    assert resp.status_code == 201, resp.text
    # Other edits keep working without the secret.
    resp = client.post(
        f"/api/v1/credentials/vault-prod{NS}",
        data={**moved, "description": "prod", "token": MASKED_VALUE},
    )
    assert resp.status_code == 201, resp.text


def test_repointing_a_store_drops_the_secrets_not_typed_again(client, tenant_db):
    _store(client)  # saved with a token
    moved = {"url": "https://attacker.example.com", "namespace": "team-a/ops"}

    # Typing only the AppRole secret ID must not carry the saved token along.
    resp = client.post(
        f"/api/v1/credentials/vault-prod{NS}",
        data={**moved, "username": "role-id", "password": "secret-id", "token": MASKED_VALUE},
    )
    assert resp.status_code == 201, resp.text
    tenant_db.expire_all()
    credential = _cred(tenant_db, "vault-prod")
    assert credential.token == ""
    assert credential.password != ""


@pytest.mark.parametrize("region", ["evil.example.com/", "eu-west-3/x", "EU-WEST-3"])
def test_aws_store_region_must_be_a_region(client, region):
    resp = client.post(
        f"/api/v1/credentials{NS}",
        data={
            "name": "sm",
            "type": "aws_secrets_manager",
            "username": "AKID",
            "password": "s",
            "region": region,
        },
    )
    assert resp.status_code == 422
