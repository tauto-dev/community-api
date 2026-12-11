"""Cloud credential → sync pod env mapping."""

from types import SimpleNamespace

import pytest

from tenant.models.Credential import CredentialType
from tenant.services.cloud_credentials import GCP_KEY_FILE, cloud_env

pytestmark = pytest.mark.unit


def _cred(type_, **kw):
    base = {"username": "", "password": "", "key": "", "token": "", "inputs": {}}
    return SimpleNamespace(type=type_, **(base | kw))


def _decrypt(value: str) -> str:
    return value.removeprefix("enc:")


@pytest.mark.parametrize(
    ("cred", "env", "files"),
    [
        (
            _cred(CredentialType.AWS, username="AKIA", password="enc:s3cret"),
            {"AWS_ACCESS_KEY_ID": "AKIA", "AWS_SECRET_ACCESS_KEY": "s3cret"},
            {},
        ),
        (
            _cred(CredentialType.AZURE, username="cid", password="enc:sec", inputs={"tenant": "t"}),
            {"AZURE_CLIENT_ID": "cid", "AZURE_SECRET": "sec", "AZURE_TENANT": "t"},
            {},
        ),
        (
            _cred(CredentialType.GCP, key="enc:{}", inputs={"project": "p"}),
            {
                "GCP_AUTH_KIND": "serviceaccount",
                "GCP_SERVICE_ACCOUNT_FILE": GCP_KEY_FILE,
                "GCP_PROJECT": "p",
            },
            {GCP_KEY_FILE: "{}"},
        ),
        (
            _cred(
                CredentialType.VMWARE,
                username="u",
                password="enc:p",
                inputs={"host": "vc", "validate_certs": False},
            ),
            {
                "VMWARE_HOST": "vc",
                "VMWARE_USER": "u",
                "VMWARE_PASSWORD": "p",
                "VMWARE_VALIDATE_CERTS": "false",
            },
            {},
        ),
    ],
)
def test_cloud_env(cred, env, files):
    assert cloud_env(cred, _decrypt) == (env, files)


def test_non_cloud_type_is_refused():
    with pytest.raises(ValueError):
        cloud_env(_cred(CredentialType.SERVER), _decrypt)
