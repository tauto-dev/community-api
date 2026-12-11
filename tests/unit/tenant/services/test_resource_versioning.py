from datetime import UTC, datetime

import pytest

from tenant.models.ConnectedNetwork import ConnectedNetwork, ConnectedNetworkType
from tenant.models.Credential import Credential, CredentialType
from tenant.services.resource_versioning import (
    _snapshot_resource,
    get_latest_revision,
    get_version,
    list_versions,
    record_version,
)

pytestmark = pytest.mark.unit


def test_snapshot_resource_masks_sensitive_credential_fields():
    credential = Credential(
        name="git-creds",
        type=CredentialType.GIT,
        username="octocat",
        password="server-secret",
        token="git-secret",
        root_password="root-secret",
        key="ssh-key",
        createdBy="alice",
    )

    snapshot = _snapshot_resource(credential, "credentials")

    assert snapshot["name"] == "git-creds"
    assert snapshot["username"] == "octocat"
    assert snapshot["password"] == "••••••••"
    assert snapshot["token"] == "••••••••"
    assert snapshot["root_password"] == "••••••••"
    assert snapshot["key"] == "••••••••"


def test_snapshot_resource_masks_connected_network_config():
    network = ConnectedNetwork(name="vpn-1", type=ConnectedNetworkType.WIREGUARD, description="")
    network.config = '{"private_key": "wg-secret"}'

    snapshot = _snapshot_resource(network, "connected-networks")

    assert snapshot["name"] == "vpn-1"
    assert snapshot["type"] == "wireguard"
    assert snapshot["config"] == "••••••••"


def test_record_and_query_versions_for_credential(tenant_db):
    now = datetime.now(UTC)
    credential = Credential(
        name="git-creds",
        type=CredentialType.GIT,
        username="octocat",
        token="encrypted-token",
        createdBy="alice",
    )
    credential.updatedAt = now
    tenant_db.add(credential)
    tenant_db.commit()

    first_revision = record_version(
        tenant_db,
        credential,
        "credentials",
        "create",
        "alice",
    )
    credential.username = "hubot"
    second_revision = record_version(
        tenant_db,
        credential,
        "credentials",
        "update",
        "bob",
    )
    tenant_db.commit()

    versions, total = list_versions(
        tenant_db,
        "credentials",
        credential.id,
        include_snapshot=True,
    )
    latest = get_version(tenant_db, "credentials", credential.id, 2)

    assert first_revision == 1
    assert second_revision == 2
    assert total == 2
    assert sorted(item["revision"] for item in versions) == [1, 2]
    versions_by_revision = {item["revision"]: item for item in versions}
    assert versions_by_revision[2]["snapshot"]["username"] == "hubot"
    assert versions_by_revision[2]["snapshot"]["token"] == "••••••••"
    assert latest["revision"] == 2
    assert latest["action"] == "update"
    assert latest["snapshot"]["username"] == "hubot"
    assert get_latest_revision(tenant_db, "credentials", credential.id) == 2


def test_snapshot_resource_serializes_datetime_values():
    now = datetime.now(UTC)
    credential = Credential(name="server-creds", createdBy="alice")
    credential.createdAt = now
    credential.updatedAt = now

    snapshot = _snapshot_resource(credential, "credentials")

    assert snapshot["createdAt"] == now.isoformat()
    assert snapshot["updatedAt"] == now.isoformat()


def test_unknown_resource_type_returns_empty_results(tenant_db):
    resource = type("Resource", (), {"id": 1})()
    assert record_version(tenant_db, resource, "unknown", "create", "alice") == 0
    assert list_versions(tenant_db, "unknown", 1) == ([], 0)
    assert get_version(tenant_db, "unknown", 1, 1) is None
    assert get_latest_revision(tenant_db, "unknown", 1) is None
