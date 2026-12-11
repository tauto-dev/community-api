"""Play form (request) and response schemas."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator

from shared.web.schemas import EntityOut, ResponseModel
from tenant.services.run_overrides import LAUNCH_OPTIONS

# Name-like columns are String(64); description String(1024), environment String(4096).
_Name = Field(None, max_length=64)

LaunchOption = Literal[LAUNCH_OPTIONS]  # type: ignore[valid-type]


class PlayForm(BaseModel):
    """Settings posted as ``application/x-www-form-urlencoded`` on create and update."""

    description: str = Field("", max_length=1024)
    project: str | None = _Name
    inventory: str | None = _Name
    environment: str = Field("", max_length=4096)
    verbosity: int = Field(0, ge=0, le=4)
    check_mode: bool = False
    diff_mode: bool = False
    tags: str = Field("", max_length=1024)
    skip_tags: str = Field("", max_length=1024)
    limit: str = Field("", max_length=512)
    forks: int = Field(5, ge=1, le=100)
    become: bool = False
    connection_timeout: int = Field(30, ge=1, le=3600)
    run_on: Literal["auto", "customer", "tauto"] = "auto"
    ansible_version: str = Field("", max_length=64)
    connected_network: str | None = _Name
    vault_credentials: list[Annotated[str, Field(max_length=64)]] = Field(
        default_factory=list,
        max_length=20,
        description="Vault credential names; several need distinct vault IDs",
    )
    locked_launch_options: list[LaunchOption] = Field(
        default_factory=list, description="Launch options a run may not change"
    )
    runner: str | None = Field(
        None, max_length=64, description="Pinned runner name (run_on=customer only)"
    )
    survey: str = Field(
        "", max_length=65536, description="Survey questions as a JSON list; empty = no survey"
    )

    @field_validator(
        "verbosity",
        "forks",
        "connection_timeout",
        "check_mode",
        "diff_mode",
        "become",
        mode="before",
    )
    @classmethod
    def _blank_means_default(cls, value, info):
        """The front posts these from hidden inputs, and a cleared field arrives
        as an empty string: that is "not set", not an invalid number."""
        if isinstance(value, str) and not value.strip():
            return cls.model_fields[info.field_name].default
        return value


class PlayCreateForm(PlayForm):
    name: str = Field(..., min_length=1, max_length=64)


class PlayUpdateForm(PlayForm):
    name: str | None = Field(None, max_length=64)
    # Survey answers for the saved launches a survey change breaks, as a JSON
    # list of {kind, name, step, survey_answers} (tenant/services/survey_impact.py).
    launch_answers: str = Field("", max_length=262144)


class SurveyImpactIn(BaseModel):
    survey: str = Field("", max_length=65536, description="The draft survey, as the form sends it")


class SurveyImpact(BaseModel):
    """A saved launch of the play that the draft survey breaks."""

    kind: Literal["workflow", "schedule"]
    name: str
    step: str = ""
    step_label: str = ""
    problem: str
    answers: dict[str, Any] = Field(default_factory=dict)


class SurveyImpactResponse(ResponseModel):
    data: list[SurveyImpact]


class PlaySummary(EntityOut):
    """Play row as returned by the list endpoint."""

    inventory: str | None = None
    project: str | None = None
    connected_network: str | None = None
    connected_network_id: int | None = None
    vault_credentials: list[str] = Field(default_factory=list)
    locked_launch_options: list[str] = Field(default_factory=list)
    survey: list[dict[str, Any]] = Field(default_factory=list)
    run_on: str = "auto"
    runner: str | None = None
    ansible_version: str = ""
    verbosity: int = 0
    check_mode: bool = False
    diff_mode: bool = False
    tags: str = ""
    skip_tags: str = ""
    limit: str = ""
    forks: int = 5
    become: bool = False
    connection_timeout: int = 30


class PlayOut(PlaySummary):
    """Play as returned by the detail endpoint."""

    description: str = ""
    environment: str = ""
    # Whether the provisioning callback is on (tenant/services/provisioning_callback.py)
    callback_enabled: bool = False


class AnsibleVersionsResponse(ResponseModel):
    """Runner version labels configured in ``ANSIBLE_IMAGES``."""

    data: list[str]
