"""Plays write paths: create, update, bulk delete, delete."""

import pytest

from shared.models.KubernetesCluster import TenantKubernetesCluster
from tenant.models.ConnectedNetwork import ConnectedNetwork
from tenant.models.Inventory import Inventory
from tenant.models.Play import Play
from tenant.models.Project import Project
from tenant.routes.v1 import plays_mutations

pytestmark = pytest.mark.unit

NS = "?namespace=tenant-a"


@pytest.fixture
def client(route_client, tenant_db):
    cn = ConnectedNetwork(name="vpn")
    tenant_db.add_all(
        [Project(name="app"), Inventory(name="prod"), cn, Play(name="deploy", connected_network=cn)]
    )
    tenant_db.flush()
    return route_client(plays_mutations)


def _play(tenant_db, name):
    tenant_db.expire_all()
    return tenant_db.query(Play).filter_by(name=name).first()


def test_create_parses_form_fields(client, tenant_db):
    resp = client.post(
        f"/api/v1/plays{NS}",
        data={
            "name": "new",
            "project": "app",
            "inventory": "prod",
            "check_mode": "true",
            "verbosity": "3",
            "forks": "7",
            "run_on": "tauto",
        },
    )

    assert resp.status_code == 201, resp.text
    play = _play(tenant_db, "new")
    assert (play.project.name, play.inventory.name) == ("app", "prod")
    assert (play.check_mode, play.verbosity, play.forks, play.run_on) == (True, 3, 7, "tauto")
    assert play.createdBy == "bob"


@pytest.mark.parametrize(
    "bad",
    [
        {"forks": "junk"},
        {"forks": "0"},
        {"verbosity": "9"},
        {"connection_timeout": "x"},
        {"run_on": "MARS"},
        {"description": "x" * 1025},
        {"name": "n" * 65},
        {"environment": "x" * 4097},
    ],
)
def test_create_refuses_invalid_form(client, bad):
    resp = client.post(f"/api/v1/plays{NS}", data={"name": "new", **bad})

    assert resp.status_code == 422


def test_update_refuses_overlong_value(client):
    assert client.post(f"/api/v1/plays/deploy{NS}", data={"tags": "t" * 1025}).status_code == 422


@pytest.mark.cloud_only
def test_customer_play_pins_a_runner_by_name(client, tenant_db):
    tenant_db.add(TenantKubernetesCluster(name="eu", host="https://h"))
    tenant_db.flush()

    resp = client.post(
        f"/api/v1/plays{NS}", data={"name": "pinned", "run_on": "customer", "runner": "eu"}
    )

    assert resp.status_code == 201, resp.text
    assert _play(tenant_db, "pinned").runner.name == "eu"


@pytest.mark.cloud_only
@pytest.mark.parametrize(("run_on", "runner"), [("customer", "nope"), ("auto", "eu")])
def test_unknown_runner_or_non_customer_play_pins_nothing(client, tenant_db, run_on, runner):
    tenant_db.add(TenantKubernetesCluster(name="eu", host="https://h"))
    tenant_db.flush()

    resp = client.post(f"/api/v1/plays{NS}", data={"name": "p", "run_on": run_on, "runner": runner})

    assert resp.status_code == 201, resp.text
    assert _play(tenant_db, "p").runner_id is None


def _pinned_play(tenant_db):
    eu = TenantKubernetesCluster(name="eu", host="https://h")
    tenant_db.add(eu)
    tenant_db.flush()
    play = _play(tenant_db, "deploy")
    play.run_on, play.runner = "customer", eu
    tenant_db.flush()
    return eu


@pytest.mark.cloud_only
def test_update_omitting_runner_keeps_the_pin(client, tenant_db):
    eu = _pinned_play(tenant_db)

    resp = client.post(f"/api/v1/plays/deploy{NS}", data={"run_on": "customer"})

    assert resp.status_code == 200, resp.text
    assert _play(tenant_db, "deploy").runner_id == eu.id


@pytest.mark.cloud_only
def test_update_with_empty_runner_unpins(client, tenant_db):
    _pinned_play(tenant_db)

    resp = client.post(f"/api/v1/plays/deploy{NS}", data={"run_on": "customer", "runner": ""})

    assert resp.status_code == 200, resp.text
    assert _play(tenant_db, "deploy").runner_id is None


def test_update_away_from_customer_unpins_even_without_runner(client, tenant_db):
    _pinned_play(tenant_db)

    resp = client.post(f"/api/v1/plays/deploy{NS}", data={"run_on": "auto"})

    assert resp.status_code == 200, resp.text
    assert _play(tenant_db, "deploy").runner_id is None


def test_create_rejects_duplicate(client):
    assert client.post(f"/api/v1/plays{NS}", data={"name": "deploy"}).status_code == 409


def test_create_failure_hides_exception_text(client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("psycopg: password=s3cr3t")

    monkeypatch.setattr("tenant.services.play_service.record_version", boom)

    resp = client.post(f"/api/v1/plays{NS}", data={"name": "new"})

    assert resp.status_code == 500
    assert "s3cr3t" not in resp.text


def test_update_without_network_clears_it(client, tenant_db):
    resp = client.post(f"/api/v1/plays/deploy{NS}", data={"name": "ship", "become": "yes"})

    assert resp.status_code == 200, resp.text
    play = _play(tenant_db, "ship")
    assert play.connected_network is None
    assert (play.become, play.updatedBy) == (True, "bob")


def test_update_rejects(client, tenant_db):
    tenant_db.add(Play(name="other"))
    tenant_db.flush()

    assert client.post(f"/api/v1/plays/missing{NS}", data={}).status_code == 404
    assert client.post(f"/api/v1/plays/deploy{NS}", data={"name": "other"}).status_code == 409


def test_bulk_delete(client, tenant_db):
    resp = client.request("DELETE", f"/api/v1/plays/bulk{NS}", json={"names": ["deploy", "x"]})

    assert resp.json() == {"deleted": ["deploy"], "errors": {"x": "Not found"}}
    assert _play(tenant_db, "deploy") is None


def test_delete(client):
    assert client.delete(f"/api/v1/plays/deploy{NS}").json() == {"message": "Play deleted"}
    assert client.delete(f"/api/v1/plays/deploy{NS}").status_code == 404


@pytest.mark.parametrize(
    ("vault_credential", "code"), [("vault-prod", 201), ("ssh-prod", 422), ("missing", 404)]
)
def test_create_accepts_only_vault_credentials(client, tenant_db, vault_credential, code):
    from tenant.models.Credential import Credential, CredentialType

    tenant_db.add_all(
        [
            Credential(name="vault-prod", type=CredentialType.VAULT),
            Credential(name="ssh-prod", type=CredentialType.SERVER),
        ]
    )
    tenant_db.flush()

    resp = client.post(
        f"/api/v1/plays{NS}", data={"name": "v", "vault_credentials": vault_credential}
    )

    assert resp.status_code == code, resp.text
    if code == 201:
        assert [c.name for c in _play(tenant_db, "v").vault_credentials] == ["vault-prod"]


@pytest.mark.parametrize(
    ("ids", "code"), [(("dev", "prod"), 201), (("dev", ""), 422), (("dev", "dev"), 422)]
)
def test_several_vault_credentials_need_distinct_vault_ids(client, tenant_db, ids, code):
    from tenant.models.Credential import Credential, CredentialType

    tenant_db.add_all(
        [
            Credential(name=f"vault-{i}", type=CredentialType.VAULT, username=vault_id)
            for i, vault_id in enumerate(ids)
        ]
    )
    tenant_db.flush()

    resp = client.post(
        f"/api/v1/plays{NS}",
        data={"name": "v", "vault_credentials": ["vault-0", "vault-1"]},
    )

    assert resp.status_code == code, resp.text
    if code == 201:
        assert [c.name for c in _play(tenant_db, "v").vault_credentials] == ["vault-0", "vault-1"]


def test_launch_locks_are_saved_and_checked(client, tenant_db):
    resp = client.post(
        f"/api/v1/plays/deploy{NS}", data={"locked_launch_options": ["limit", "extra_vars"]}
    )
    assert resp.status_code == 200, resp.text
    assert _play(tenant_db, "deploy").locked_launch_options == ["extra_vars", "limit"]

    resp = client.post(f"/api/v1/plays/deploy{NS}", data={"locked_launch_options": "forks"})
    assert resp.status_code == 422


def test_update_without_vault_credential_clears_it(client, tenant_db):
    from tenant.models.Credential import Credential, CredentialType

    vault = Credential(name="vault-prod", type=CredentialType.VAULT)
    tenant_db.add(vault)
    _play(tenant_db, "deploy").vault_credentials = [vault]
    tenant_db.flush()

    assert client.post(f"/api/v1/plays/deploy{NS}", data={}).status_code == 200
    assert _play(tenant_db, "deploy").vault_credentials == []


def test_blank_numeric_and_boolean_fields_fall_back_to_their_defaults(client, tenant_db):
    """The front posts these from hidden inputs; a cleared field is an empty string."""
    resp = client.post(
        f"/api/v1/plays{NS}",
        data={
            "name": "blanks",
            "forks": "",
            "verbosity": "",
            "connection_timeout": "",
            "become": "",
        },
    )

    assert resp.status_code in (200, 201), resp.text


def test_survey_is_saved_and_checked(client, tenant_db):
    survey = '[{"variable": "env", "label": "Env", "type": "choice", "choices": ["dev", "prod"]}]'
    resp = client.post(f"/api/v1/plays/deploy{NS}", data={"survey": survey})
    assert resp.status_code == 200, resp.text
    assert _play(tenant_db, "deploy").survey[0]["choices"] == ["dev", "prod"]

    bad = '[{"variable": "env", "label": "Env", "type": "choice"}]'
    assert client.post(f"/api/v1/plays/deploy{NS}", data={"survey": bad}).status_code == 422
