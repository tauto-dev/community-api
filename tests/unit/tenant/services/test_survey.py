"""Surveys: question checks, answers to variables, and secret answers at rest."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from cryptography.fernet import Fernet, MultiFernet

from tenant.schemas.credentials import MASKED_VALUE
from tenant.services.playbook_runner import PlaybookRunner
from tenant.services.run_overrides import LAUNCH_OPTIONS, RunOverrides
from tenant.services.runner_types import AnsibleCommandConfig
from tenant.services.survey import (
    SEALED,
    SurveyError,
    keep_masked,
    load_overrides,
    masked_overrides,
    parse_survey,
    stored_overrides,
    survey_vars,
)

pytestmark = pytest.mark.unit

SURVEY = [
    {
        "variable": "env",
        "label": "Environment",
        "type": "choice",
        "choices": ["dev", "prod"],
        "required": True,
    },
    {
        "variable": "replicas",
        "label": "Replicas",
        "type": "number",
        "min": 1,
        "max": 10,
        "default": 2,
    },
    {"variable": "ticket", "label": "Ticket", "type": "text", "max": 12},
    {"variable": "db_password", "label": "DB password", "type": "secret", "required": True},
]


GONE = {"variable": "gone", "label": "Gone", "type": "text"}


def _cipher():
    return MultiFernet([Fernet(Fernet.generate_key())])


def test_parse_survey_keeps_valid_questions():
    parsed = parse_survey(json.dumps(SURVEY))

    assert [q["variable"] for q in parsed] == ["env", "replicas", "ticket", "db_password"]
    assert parse_survey("") == []


@pytest.mark.parametrize(
    "questions",
    [
        [{"variable": "1bad", "label": "x", "type": "text"}],
        [{"variable": "a", "label": "x", "type": "choice"}],
        [{"variable": "a", "label": "x", "type": "text", "choices": ["y"]}],
        [{"variable": "a", "label": "x", "type": "secret", "default": "hunter2"}],
        [{"variable": "a", "label": "x", "type": "number", "default": 20, "max": 10}],
        [{"variable": "a", "label": "x", "type": "choice", "choices": ["y"], "default": "z"}],
        [{"variable": "a", "label": "x", "type": "text"}] * 2,
        [{"variable": "a", "label": "x", "type": "date"}],
    ],
)
def test_parse_survey_rejects_bad_questions(questions):
    with pytest.raises(SurveyError):
        parse_survey(json.dumps(questions))


def test_parse_survey_errors_read_as_plain_sentences():
    """The form shows the message as is: no pydantic dump, no docs link."""
    short_default = [
        {"variable": "test1", "label": "test", "type": "text", "default": "6", "min": 3}
    ]
    with pytest.raises(SurveyError) as e:
        parse_survey(json.dumps(short_default))
    assert str(e.value) == "Question 1: test: the default is invalid (at least 3 characters)"

    with pytest.raises(SurveyError) as e:
        parse_survey(json.dumps([SURVEY[0], {"variable": "b", "label": "", "type": "text"}]))
    assert str(e.value) == "Question 2, label: String should have at least 1 character"

    with pytest.raises(SurveyError) as e:
        parse_survey("{not json")
    assert str(e.value) == "Invalid survey: not valid JSON"


def test_answers_become_typed_variables_with_defaults():
    values = survey_vars(SURVEY, {"env": "prod", "replicas": "3", "db_password": "s3cret"})

    # Unanswered optional "ticket" sets nothing; "replicas" is a number.
    assert values == {"env": "prod", "replicas": 3, "db_password": "s3cret"}
    assert survey_vars(SURVEY, {"env": "dev", "db_password": "x"})["replicas"] == 2


@pytest.mark.parametrize(
    "answers",
    [
        {"db_password": "x"},  # env required
        {"env": "staging", "db_password": "x"},
        {"env": "dev", "replicas": 11, "db_password": "x"},
        {"env": "dev", "replicas": True, "db_password": "x"},
        {"env": "dev", "ticket": "x" * 13, "db_password": "x"},
        {"env": "dev", "db_password": "x", "other": 1},
        {"env": "dev", "db_password": MASKED_VALUE},
        {"env": "dev", "db_password": {SEALED: "forged"}},
    ],
)
def test_bad_answers_are_refused(answers):
    with pytest.raises(SurveyError):
        survey_vars(SURVEY, answers)


def test_secret_answers_are_sealed_at_rest_and_masked_in_responses():
    cipher = _cipher()
    launch = RunOverrides(limit="web", survey_answers={"env": "dev", "db_password": "s3cret"})

    stored = stored_overrides(launch, SURVEY, cipher)

    assert "s3cret" not in stored
    shown = masked_overrides(json.loads(stored))
    assert shown["survey_answers"] == {"env": "dev", "db_password": MASKED_VALUE}
    back = load_overrides(stored, cipher)
    assert back.survey_answers == {"env": "dev", "db_password": "s3cret"}
    assert back.limit == "web"
    with pytest.raises(SurveyError):
        load_overrides(stored, _cipher())  # another namespace's key


def test_a_replayed_launch_drops_answers_to_removed_questions():
    """A saved launch (schedule, workflow step, rerun) keeps working after the
    play loses a question; a launch typed now still refuses an unknown one."""
    cipher = _cipher()
    stored = stored_overrides(
        RunOverrides(survey_answers={"env": "dev", "gone": "x"}), SURVEY + [GONE], cipher
    )

    launch = load_overrides(stored, cipher, survey=SURVEY[:1])

    assert launch.survey_answers == {"env": "dev"}
    assert survey_vars(SURVEY[:1], launch.survey_answers) == {"env": "dev"}
    with pytest.raises(SurveyError, match="Not a survey question: gone"):
        survey_vars(SURVEY[:1], {"env": "dev", "gone": "x"})


def test_a_masked_secret_sent_back_keeps_the_stored_one():
    assert keep_masked({"db_password": MASKED_VALUE, "env": "prod"}, {"db_password": "old"}) == {
        "db_password": "old",
        "env": "prod",
    }


def test_survey_answers_are_not_a_lockable_launch_option():
    assert "survey_answers" not in LAUNCH_OPTIONS
    assert RunOverrides(survey_answers={"a": 1}).changes() == {}


def test_runner_refuses_a_launch_with_bad_answers():
    play = SimpleNamespace(project=object(), locked_launch_options=[], survey=SURVEY)

    result = PlaybookRunner().run(play, "key", "job-1", "tenant-a", "user-1", launch=None)

    assert result.status_code == 422
    assert "Environment is required" in result.message


def test_answers_go_in_a_secret_given_last():
    from tenant.services.run_preflight import PreflightArtifacts

    runner = PlaybookRunner()
    runner._kube_manager = MagicMock()
    runner._kube_manager.create_configmap.return_value = (True, "ok", 201)
    runner._kube_manager.create_secret.return_value = (True, "ok", 201)
    play = SimpleNamespace(environment="", launch_vars="")

    runner._create_job_resources(
        "job-1", "tenant-a", play, None, PreflightArtifacts("{}"), {"db_password": "s3cret"}
    )

    configmap = runner._kube_manager.create_configmap.call_args.args[2]
    assert "s3cret" not in json.dumps(configmap)
    secrets = {c.args[0]: c.args[2] for c in runner._kube_manager.create_secret.call_args_list}
    assert json.loads(secrets["job-1-survey"]["survey.yml"]) == {"db_password": "s3cret"}

    config = AnsibleCommandConfig(
        project_url="https://git.example.com/acme/infra.git",
        branch="main",
        playbook_path="/site.yml",
        project_dir="infra",
        has_launch_vars=True,
        has_survey=True,
    )
    script = PlaybookRunner._build_ansible_command(config)[2]
    assert "-e @env/launch.yml -e @survey/survey.yml" in script
    volumes = PlaybookRunner._get_configmap_volumes("job-1", False, has_survey=True)
    assert any(v.get("secret_name") == "job-1-survey" for v in volumes)
