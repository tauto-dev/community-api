"""Launch-time overrides: what a single run may change from the play's saved settings."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_overrides import RunOverrides, with_overrides
from tenant.services.runner_types import AnsibleCommandConfig, JobResult

pytestmark = pytest.mark.unit


def _play(**fields):
    base = {
        "environment": "who: play",
        "project": SimpleNamespace(
            url="https://git.example.com/acme/infra.git",
            path="site.yml",
            branch="main",
            credential=None,
        ),
        "forks": 5,
        "connection_timeout": 30,
        "tags": "deploy",
        "skip_tags": "",
        "limit": "",
        "verbosity": 0,
        "check_mode": False,
        "diff_mode": False,
        "become": False,
    }
    return SimpleNamespace(**{**base, **fields})


def test_only_given_fields_replace_the_play_values():
    play = _play()
    run_as = with_overrides(play, RunOverrides(limit="web-1", check_mode=True, extra_vars="x: 1"))

    assert (run_as.limit, run_as.check_mode, run_as.launch_vars) == ("web-1", True, "x: 1")
    assert run_as.tags == "deploy"  # not overridden
    assert run_as.project is play.project
    assert with_overrides(play, None) is play
    assert with_overrides(play, RunOverrides()) is play


@pytest.mark.parametrize(
    "fields",
    [{"extra_vars": "- not a mapping"}, {"verbosity": 9}, {"inventory": "other"}],
)
def test_invalid_overrides_are_rejected(fields):
    with pytest.raises(ValidationError):
        RunOverrides(**fields)


def test_overridden_values_go_through_the_same_input_checks():
    run_as = with_overrides(_play(), RunOverrides(limit="web;rm -rf /"))

    result = PlaybookRunner()._build_run_config(run_as, "", "tenant-a")

    assert isinstance(result, JobResult)
    assert result.status_code == 400


def test_launch_vars_are_passed_after_the_play_vars_so_they_win():
    run_as = with_overrides(_play(), RunOverrides(extra_vars="who: launch", tags="db"))
    config, _ = PlaybookRunner()._build_run_config(run_as, "", "tenant-a")

    script = PlaybookRunner._build_ansible_command(config)[2]

    assert "-e @env/env.yml -e @env/launch.yml --tags db" in script
    volumes = PlaybookRunner._get_configmap_volumes("job-1", False, has_launch_vars=True)
    assert any(v["sub_path"] == "launch.yml" for v in volumes)


def test_launch_vars_land_in_the_env_configmap():
    from tenant.services.run_preflight import PreflightArtifacts

    runner = PlaybookRunner()
    runner._kube_manager = MagicMock()
    runner._kube_manager.create_configmap.return_value = (True, "ok", 201)
    runner._kube_manager.create_secret.return_value = (True, "ok", 201)

    run_as = with_overrides(_play(), RunOverrides(extra_vars="who: launch"))
    runner._create_job_resources("job-1", "tenant-a", run_as, None, PreflightArtifacts("{}"))

    data = runner._kube_manager.create_configmap.call_args.args[2]
    assert data == {"env.yml": "who: play", "launch.yml": "who: launch"}


def test_no_overrides_keeps_the_command_unchanged():
    config = AnsibleCommandConfig(
        project_url="https://git.example.com/acme/infra.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="infra",
    )

    assert "launch.yml" not in PlaybookRunner._build_ansible_command(config)[2]


def test_locked_overrides_reports_only_locked_changes():
    from tenant.services.run_overrides import locked_overrides

    play = SimpleNamespace(limit="web", check_mode=False)
    locks = ["limit", "extra_vars", "check_mode"]

    assert locked_overrides(locks, play, None) == []
    assert locked_overrides([], play, RunOverrides(limit="db")) == []
    assert locked_overrides(locks, play, RunOverrides(tags="x")) == []
    # Setting a locked option to the value it already has changes nothing.
    assert locked_overrides(locks, play, RunOverrides(limit="web", check_mode=False)) == []
    assert locked_overrides(locks, play, RunOverrides(limit="db", extra_vars="a: 1")) == [
        "extra_vars",
        "limit",
    ]


def test_runner_refuses_a_launch_that_changes_a_locked_option():
    play = SimpleNamespace(project=object(), locked_launch_options=["extra_vars"], limit="")

    result = PlaybookRunner().run(
        play, "key", "job-1", "tenant-a", "user-1", launch=RunOverrides(extra_vars="a: 1")
    )

    assert result.status_code == 422
    assert "extra_vars" in result.message


SHA = "0123abcd" * 5


def test_a_pushed_commit_is_checked_out_after_the_clone_on_its_branch():
    from tenant.services.run_overrides import PushOverrides

    run_as = with_overrides(_play(), PushOverrides(git_branch="release/1", git_commit=SHA))
    config, _ = PlaybookRunner()._build_run_config(run_as, "", "tenant-a")

    assert (config.branch, config.commit) == ("release/1", SHA)
    script = PlaybookRunner._build_ansible_command(config)[2]
    assert (
        f"clone -b release/1 -- https://git.example.com/acme/infra.git infra; git -C infra checkout --detach {SHA};"
        in script
    )
    # The play's project itself is untouched.
    assert run_as.project.url == "https://git.example.com/acme/infra.git"
    assert _play().project.branch == "main"


def test_a_typed_launch_cannot_pick_a_commit():
    with pytest.raises(ValidationError):
        RunOverrides.model_validate({"git_commit": SHA})


def test_a_bad_commit_is_refused_before_the_run():
    from tenant.services.run_overrides import PushOverrides

    with pytest.raises(ValidationError):
        PushOverrides(git_commit="$(id)")
    project = SimpleNamespace(**{**vars(_play().project), "commit": "main; id"})
    result = PlaybookRunner()._build_run_config(_play(project=project), "", "tenant-a")
    assert isinstance(result, JobResult) and result.status_code == 400


def test_a_rerun_replays_the_pushed_commit():
    from tenant.services.run_overrides import PushOverrides
    from tenant.services.survey import load_overrides, stored_overrides

    launch = PushOverrides(extra_vars="a: 1", git_branch="main", git_commit=SHA)
    stored = stored_overrides(launch, None, MagicMock())

    assert load_overrides(stored, MagicMock()) == launch
