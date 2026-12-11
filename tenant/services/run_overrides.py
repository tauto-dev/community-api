"""Launch-time overrides: run a play with other extra vars, limit, tags or modes.

Running a play needs ``runs: w``, editing it ``plays: w``. A play's
``locked_launch_options`` name the overrides a launch may not use, so a role
that can only run a play cannot change, say, its limit or extra vars.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from tenant.services.vars_yaml import parse_vars_yaml


class RunOverrides(BaseModel):
    """Fields left out (None) keep the play's saved value."""

    model_config = ConfigDict(extra="forbid")

    extra_vars: str = Field(default="", description="YAML mapping; wins over the play's variables")
    limit: str | None = None
    tags: str | None = None
    skip_tags: str | None = None
    check_mode: bool | None = None
    diff_mode: bool | None = None
    verbosity: int | None = Field(default=None, ge=0, le=4)
    # Answers to the play's survey (tenant/services/survey.py), by variable.
    # Not a play attribute and not lockable: the survey itself is the contract.
    survey_answers: dict[str, Any] | None = Field(default=None, max_length=50)

    @field_validator("extra_vars")
    @classmethod
    def _extra_vars_are_a_mapping(cls, value: str) -> str:
        parse_vars_yaml(value)  # ValueError becomes a 422
        return value

    def changes(self) -> dict[str, Any]:
        """The play attributes this launch replaces."""
        values = self.model_dump(exclude_none=True, exclude={"extra_vars", "survey_answers"})
        if self.extra_vars.strip():
            values["launch_vars"] = self.extra_vars
        return values


LAUNCH_OPTIONS: tuple[str, ...] = tuple(
    f for f in RunOverrides.model_fields if f != "survey_answers"
)


class PushOverrides(RunOverrides):
    """A webhook's launch: also the pushed branch and commit.

    Never a request body (``RunOverrides`` forbids these fields), so only a
    signed push picks the code a run checks out. Stored on the Run like any
    launch, so a rerun checks out the same commit.
    """

    git_branch: str | None = Field(default=None, max_length=255)
    git_commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,64}$")

    def changes(self) -> dict[str, Any]:
        values = super().changes()
        values.pop("git_branch", None)
        values.pop("git_commit", None)
        return values


def locked_overrides(locks, base, overrides: RunOverrides | None) -> list[str]:
    """The *locks* (field names) that *overrides* would change on *base*.

    Setting a locked option to the value *base* already has is not a change.
    """
    if overrides is None or not locks:
        return []
    changed = []
    for field in sorted(set(locks)):
        if field == "extra_vars":
            if overrides.extra_vars.strip():
                changed.append(field)
            continue
        value = getattr(overrides, field, None)
        if value is not None and value != getattr(base, field, None):
            changed.append(field)
    return changed


def locked_message(fields: list[str]) -> str:
    return "This play does not allow changing at launch: " + ", ".join(fields)


class _PlayWithOverrides:
    """Reads like the play, except for the overridden attributes."""

    def __init__(self, play, values: dict[str, Any]):
        self._play = play
        self._values = values

    def __getattr__(self, name: str):
        values = self.__dict__["_values"]
        if name in values:
            return values[name]
        return getattr(self.__dict__["_play"], name)


def with_overrides(play, overrides: RunOverrides | None):
    """*play* as this launch should run it."""
    if overrides is None:
        return play
    values = overrides.changes()
    commit = getattr(overrides, "git_commit", None)
    if commit and getattr(play, "project", None) is not None:
        branch = getattr(overrides, "git_branch", None) or play.project.branch
        values["project"] = _PlayWithOverrides(play.project, {"branch": branch, "commit": commit})
    return _PlayWithOverrides(play, values) if values else play
