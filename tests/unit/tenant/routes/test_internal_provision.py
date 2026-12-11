"""Tenant database provisioning, for root's namespace creation: root ships no
tenant code, so the tenant API creates and migrates new tenant databases."""

from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.errors import DuplicateDatabase
from sqlalchemy.exc import ProgrammingError

from tenant.routes import internal
from tenant.services.tenant_provisioning import DatabaseExists, provision_tenant_database

pytestmark = pytest.mark.unit

_SECRET = "s" * 40
_PROVISIONING = "tenant.services.tenant_provisioning"


@pytest.fixture
def client():
    with patch("shared.security.auth.auth_config.internal_shared_secret", _SECRET):
        app = FastAPI()
        app.include_router(internal.router)
        yield TestClient(app)


def _post(client, name, secret=_SECRET):
    return client.post(
        f"/internal/v1/tenant/provision/{name}", headers={"X-Internal-Secret": secret}
    )


@pytest.mark.parametrize(
    ("side_effect", "expected"),
    [(None, 201), (DatabaseExists("teamone"), 409), (RuntimeError("migration"), 500)],
)
def test_provision_route_answers(client, side_effect, expected):
    with patch.object(internal, "provision_tenant_database", side_effect=side_effect) as prov:
        response = _post(client, "teamone")

    assert response.status_code == expected
    prov.assert_called_once_with("teamone")


@pytest.mark.parametrize("name", ["tauto", "root", "1team", "Team"])
def test_provision_route_refuses_reserved_and_invalid_names(client, name):
    with patch.object(internal, "provision_tenant_database") as prov:
        response = _post(client, name)

    assert response.status_code == 422
    prov.assert_not_called()


def test_provision_route_needs_the_internal_secret(client):
    with patch.object(internal, "provision_tenant_database") as prov:
        response = _post(client, "teamone", secret="wrong")

    assert response.status_code == 401
    prov.assert_not_called()


def test_existing_database_is_refused_and_never_dropped():
    exists = ProgrammingError("CREATE DATABASE", {}, DuplicateDatabase())
    with (
        patch(f"{_PROVISIONING}.DatabaseManager") as dbm,
        patch(f"{_PROVISIONING}.TenantMigrationManager") as mgr,
    ):
        dbm.create_database.side_effect = exists
        with pytest.raises(DatabaseExists):
            provision_tenant_database("teamone")

    mgr.return_value.upgrade.assert_not_called()
    dbm.drop_database.assert_not_called()


def test_failed_migration_drops_only_the_database_it_created():
    with (
        patch(f"{_PROVISIONING}.DatabaseManager") as dbm,
        patch(f"{_PROVISIONING}.TenantMigrationManager") as mgr,
    ):
        mgr.return_value.upgrade.side_effect = RuntimeError("migration failed")
        with pytest.raises(RuntimeError):
            provision_tenant_database("teamone")

    dbm.create_database.assert_called_once_with("teamone", exist_ok=False)
    dbm.drop_database.assert_called_once_with("teamone")
