"""Surveys: a typed launch form on a play.

A play's ``survey`` is a list of questions, each one an Ansible variable. A
launch answers them in ``RunOverrides.survey_answers``; ``survey_vars`` checks
the answers and returns the variables the run gets, after the play's and the
launch's extra vars (so they win). They reach the pod in a Secret
(``{job}-survey``), never in the env ConfigMap.

Secret answers are stored encrypted, with the namespace's data key, wherever a
launch is kept (``Run.launch_overrides``, ``Schedule.overrides``) so a rerun or
a scheduled run can replay them, and masked in every response.
"""

import json
import math
from typing import Any, Literal

from cryptography.fernet import InvalidToken
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from tenant.schemas.credentials import MASKED_VALUE

MAX_QUESTIONS = 50
MAX_TEXT = 4096
# Stored form of a secret answer: {"$sealed": "<fernet token>"}.
SEALED = "$sealed"


class SurveyError(ValueError):
    """A survey or its answers are invalid (422)."""


class SurveyQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variable: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    label: str = Field(min_length=1, max_length=128)
    description: str = Field("", max_length=512)
    type: Literal["text", "number", "choice", "secret"]
    required: bool = False
    default: str | int | float | None = None
    choices: list[str] = Field(default_factory=list, max_length=MAX_QUESTIONS)
    # Bounds of a number, or the length of a text or secret.
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _consistent(self):
        if self.type == "choice":
            if not self.choices or len(set(self.choices)) != len(self.choices):
                raise ValueError(f"{self.variable}: a choice needs distinct choices")
        elif self.choices:
            raise ValueError(f"{self.variable}: only a choice has choices")
        if self.type == "secret" and self.default not in (None, ""):
            raise ValueError(f"{self.variable}: a secret can't have a default")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"{self.variable}: min is above max")
        if self.default not in (None, ""):
            try:
                check_answer(self, self.default)
            except SurveyError as e:
                detail = str(e).removeprefix(f"{self.label}: ")
                raise ValueError(f"{self.label}: the default is invalid ({detail})") from None
        return self


_questions = TypeAdapter(list[SurveyQuestion])


def parse_survey(raw: str | list | None) -> list[dict[str, Any]]:
    """The survey a play stores, from the form's JSON text. Raises SurveyError."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        raise SurveyError("Invalid survey: not valid JSON") from None
    try:
        questions = _questions.validate_python(data)
    except ValidationError as e:
        raise SurveyError(_plain(e)) from None
    if len(questions) > MAX_QUESTIONS:
        raise SurveyError(f"A survey has at most {MAX_QUESTIONS} questions")
    names = [q.variable for q in questions]
    if len(set(names)) != len(names):
        raise SurveyError("Each survey question needs its own variable")
    return [q.model_dump(exclude_defaults=True) | {"type": q.type} for q in questions]


def _plain(error: ValidationError) -> str:
    """*error* as the form shows it: one short sentence per problem, without
    pydantic's model dump and docs link."""
    parts = []
    for item in error.errors():
        msg = item["msg"].removeprefix("Value error, ")
        loc = item["loc"]
        if not loc:
            parts.append(f"Invalid survey: {msg}")
            continue
        where = f"Question {loc[0] + 1}" if isinstance(loc[0], int) else "Invalid survey"
        field = ".".join(str(part) for part in loc[1:])
        parts.append(f"{where}, {field}: {msg}" if field else f"{where}: {msg}")
    return "; ".join(parts)


def _questions_of(survey) -> list[SurveyQuestion]:
    return [SurveyQuestion.model_validate(q) for q in (survey or [])]


def check_answer(question: SurveyQuestion, value: Any) -> Any:
    """*value* as the variable gets it, or SurveyError."""
    name = question.label
    if question.type == "number":
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                raise SurveyError(f"{name}: not a number") from None
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
        ):
            raise SurveyError(f"{name}: not a number")
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if question.min is not None and value < question.min:
            raise SurveyError(f"{name}: at least {question.min:g}")
        if question.max is not None and value > question.max:
            raise SurveyError(f"{name}: at most {question.max:g}")
        return value
    if not isinstance(value, str):
        raise SurveyError(f"{name}: expected text")
    if question.type == "choice":
        if value not in question.choices:
            raise SurveyError(f"{name}: not one of the choices")
        return value
    if len(value) > MAX_TEXT:
        raise SurveyError(f"{name}: at most {MAX_TEXT} characters")
    if question.min is not None and len(value) < question.min:
        raise SurveyError(f"{name}: at least {question.min:g} characters")
    if question.max is not None and len(value) > question.max:
        raise SurveyError(f"{name}: at most {question.max:g} characters")
    return value


def survey_vars(survey, answers: dict[str, Any] | None) -> dict[str, Any]:
    """The variables a launch's *answers* give, defaults applied. Raises SurveyError.

    An unanswered optional question with no default sets nothing, so the
    playbook's own default applies.
    """
    questions = _questions_of(survey)
    answers = answers or {}
    unknown = set(answers) - {q.variable for q in questions}
    if unknown:
        raise SurveyError("Not a survey question: " + ", ".join(sorted(unknown)))
    values: dict[str, Any] = {}
    for question in questions:
        value = answers.get(question.variable)
        if value in (None, ""):
            value = question.default
        if value in (None, ""):
            if question.required:
                raise SurveyError(f"{question.label} is required")
            continue
        if value == MASKED_VALUE and question.type == "secret":
            raise SurveyError(f"{question.label}: enter the secret again")
        values[question.variable] = check_answer(question, value)
    return values


def _secret_variables(survey) -> set[str]:
    return {q["variable"] for q in (survey or []) if q.get("type") == "secret"}


def seal_answers(answers: dict[str, Any] | None, survey, cipher) -> dict[str, Any] | None:
    """*answers* with each secret one encrypted, for storage."""
    if not answers:
        return answers
    secret = _secret_variables(survey)
    return {
        name: {SEALED: cipher.encrypt(value.encode()).decode()}
        if name in secret and isinstance(value, str) and value
        else value
        for name, value in answers.items()
    }


def unseal_answers(answers: dict[str, Any] | None, cipher) -> dict[str, Any] | None:
    """Stored *answers* with their secrets decrypted. Raises SurveyError."""
    if not answers:
        return answers
    out = {}
    for name, value in answers.items():
        if isinstance(value, dict) and set(value) == {SEALED}:
            try:
                value = cipher.decrypt(value[SEALED].encode()).decode()
            except InvalidToken:
                raise SurveyError(
                    f"{name}: the stored secret can't be read, enter it again"
                ) from None
        out[name] = value
    return out


def mask_answers(answers: dict[str, Any] | None) -> dict[str, Any] | None:
    """Stored *answers* as a response shows them: sealed ones masked."""
    if not answers:
        return answers
    return {
        name: MASKED_VALUE if isinstance(value, dict) and SEALED in value else value
        for name, value in answers.items()
    }


def keep_masked(answers: dict[str, Any] | None, previous: dict[str, Any] | None):
    """*answers* where a masked secret (sent back unchanged) keeps its stored value."""
    if not answers or not previous:
        return answers
    return {
        name: previous[name] if value == MASKED_VALUE and name in previous else value
        for name, value in answers.items()
    }


def stored_overrides(launch, survey, cipher) -> str:
    """*launch* (RunOverrides) as JSON to store, its secret answers sealed."""
    sealed = seal_answers(launch.survey_answers, survey, cipher)
    return launch.model_copy(update={"survey_answers": sealed}).model_dump_json(
        exclude_defaults=True
    )


def load_overrides(raw: str, cipher, survey=None):
    """Stored RunOverrides JSON back, secrets decrypted; None for "". Raises SurveyError.

    With the play's *survey* (to replay the launch), answers to questions the
    play no longer has are dropped: removing a question must not break every
    saved schedule, workflow step and rerun. A launch typed now never comes
    through here, so it still refuses an unknown answer.
    """
    from tenant.services.run_overrides import PushOverrides, RunOverrides

    if not raw:
        return None
    data = json.loads(raw)
    answers = data.get("survey_answers")
    if answers and survey is not None:
        asked = {q["variable"] for q in survey}
        answers = {name: value for name, value in answers.items() if name in asked}
    if answers:
        data["survey_answers"] = unseal_answers(answers, cipher)
    else:
        data.pop("survey_answers", None)
    # A webhook's launch also stores the pushed commit; a typed one never does.
    pushed = "git_commit" in data or "git_branch" in data
    return (PushOverrides if pushed else RunOverrides).model_validate(data)


def masked_overrides(data: dict[str, Any] | None) -> dict[str, Any] | None:
    """Stored RunOverrides (decoded JSON) as a response shows them."""
    if data and data.get("survey_answers"):
        data = {**data, "survey_answers": mask_answers(data["survey_answers"])}
    return data
