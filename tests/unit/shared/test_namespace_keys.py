"""Each namespace's secrets are under its own data key, wrapped by the master key."""

from contextlib import contextmanager

import pytest
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from shared.crypto import fernet
from shared.models.Namespace import Namespace
from shared.models.SSOConnection import SSOConnection

pytestmark = pytest.mark.unit

MASTER = Fernet.generate_key().decode()


@pytest.fixture
def namespaces(root_db, monkeypatch):
    monkeypatch.setenv("FERNET_SECRET_KEY", MASTER)
    root_db.add_all(
        [Namespace(name="acme", createdBy="a"), Namespace(name="globex", createdBy="b")]
    )
    root_db.commit()

    @contextmanager
    def scope(_name):
        yield root_db

    monkeypatch.setattr("shared.database.session.session_scope", scope)
    return root_db


def test_a_data_key_is_created_once_and_stored_wrapped(namespaces):
    first = fernet.namespace_cipher("acme").encrypt(b"x")
    stored = namespaces.query(Namespace).filter_by(name="acme").one().data_key

    assert stored and Fernet(MASTER).decrypt(stored.encode())  # wrapped by the master key
    assert fernet.namespace_cipher("acme").decrypt(first) == b"x"
    assert namespaces.query(Namespace).filter_by(name="acme").one().data_key == stored


def test_one_tenants_ciphertext_does_not_open_in_another(namespaces):
    token = fernet.namespace_cipher("acme").encrypt(b"secret")

    with pytest.raises(InvalidToken):
        fernet.namespace_cipher("globex").decrypt(token)


def test_data_written_under_the_master_key_still_reads(namespaces):
    legacy = Fernet(MASTER).encrypt(b"old")

    assert fernet.namespace_cipher("acme").decrypt(legacy) == b"old"


def test_a_model_uses_its_namespace_key_and_reads_after_its_session_closed(namespaces, tenant_db):
    tenant_db.info["database"] = "acme"
    tenant_db.add(
        SSOConnection(
            name="kc",
            provider_type="oidc",
            issuer_url="https://idp",
            client_id="c",
            client_secret="s3cr3t",
            role_map=None,
            scim_token=None,
            scopes="openid",
        )
    )
    tenant_db.commit()

    other = Session(tenant_db.get_bind())
    other.info["database"] = "acme"
    loaded = other.query(SSOConnection).one()
    other.close()

    assert loaded.client_secret == "s3cr3t"  # detached: the loading session is gone
    with pytest.raises(InvalidToken):
        Fernet(MASTER).decrypt(loaded._client_secret.encode())  # not under the master key
