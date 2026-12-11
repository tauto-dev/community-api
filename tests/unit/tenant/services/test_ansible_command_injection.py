"""The runner executes one shell script built from customer input: tags, the
host limit, the git branch and URL, the playbook path, the vault id. None of it
may be read by the shell as anything but a single argument.

``shlex.split`` reads the script the way the shell tokenises it. A value that
was quoted comes back as one token equal to the value; an unquoted one is cut
at its spaces, so the whole value is no longer a token.
"""

import shlex

import pytest

from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.runner_types import AnsibleCommandConfig

pytestmark = pytest.mark.unit

HOSTILE = [
    "x; touch /tmp/pwned #",
    "$(touch /tmp/pwned)",
    "`touch /tmp/pwned`",
    "a'b\"c && id",
    "x\nid",
    "--extra-vars @/etc/passwd",
]


def _script(**fields) -> str:
    config = AnsibleCommandConfig(
        **{
            "project_url": "https://github.com/acme/repo.git",
            "branch": "main",
            "playbook_path": "/site.yml",
            "project_dir": "repo",
            **fields,
        }
    )
    command = PlaybookRunner._build_ansible_command(config)
    assert command[:2] == ["/bin/sh", "-c"]
    return command[2]


@pytest.mark.parametrize("value", HOSTILE)
@pytest.mark.parametrize("field", ["tags", "skip_tags", "limit", "branch", "project_url"])
def test_a_hostile_value_stays_one_shell_argument(field, value):
    assert value in shlex.split(_script(**{field: value}))


@pytest.mark.parametrize("value", HOSTILE)
def test_a_hostile_playbook_path_stays_inside_one_argument(value):
    tokens = shlex.split(_script(playbook_path=f"/{value}"))

    assert f"repo/{value}" in tokens


@pytest.mark.parametrize("value", HOSTILE)
def test_a_hostile_vault_id_stays_inside_one_argument(value):
    tokens = shlex.split(_script(vault_ids=[value]))

    assert any(token.startswith(f"{value}@") for token in tokens)


@pytest.mark.parametrize("value", HOSTILE)
def test_a_hostile_galaxy_url_stays_inside_one_argument(value):
    tokens = shlex.split(_script(galaxy_url=f"https://{value}"))

    assert f"ANSIBLE_GALAXY_SERVER_HUB_URL=https://{value}" in tokens


def test_the_git_url_cannot_be_read_as_a_git_option():
    tokens = shlex.split(_script(project_url="--upload-pack=touch /tmp/pwned"))

    # Everything after "--" is a positional argument to git clone.
    assert tokens.index("--") < tokens.index("--upload-pack=touch /tmp/pwned")


@pytest.mark.parametrize("value", HOSTILE)
def test_a_hostile_galaxy_auth_url_stays_inside_one_argument(value):
    tokens = shlex.split(
        _script(galaxy_url="https://hub.example.com/", galaxy_auth_url=f"https://{value}")
    )

    assert f"ANSIBLE_GALAXY_SERVER_HUB_AUTH_URL=https://{value}" in tokens


def test_no_galaxy_auth_url_sets_no_sso_variable():
    assert "AUTH_URL" not in _script(galaxy_url="https://hub.example.com/")
