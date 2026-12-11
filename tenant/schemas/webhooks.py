"""Inbound webhook request/response schemas. Secrets leave the API once, on create/rotate."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from shared.web.schemas import ResponseModel


class WebhookIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64)
    provider: Literal["github", "gitlab", "bitbucket", "generic"]
    play: str | None = Field(None, max_length=64)
    workflow: str | None = Field(None, max_length=64)
    branch: str = Field("*", min_length=1, max_length=255, description='Glob, e.g. "main"')
    enabled: bool = True


class WebhookOut(ResponseModel):
    name: str
    provider: str
    play: str | None = None
    workflow: str | None = None
    branch: str
    enabled: bool
    url: str
    last_delivery_at: datetime | None = None
    last_status: str = ""
    last_error: str = ""


class WebhookCreated(WebhookOut):
    # Shown this once: GitHub's and Bitbucket's "Secret", GitLab's "Secret token",
    # generic's HMAC key or X-Tauto-Token.
    secret: str


class SecretOut(ResponseModel):
    secret: str


class CallbackOut(ResponseModel):
    url: str
    # Shown this once.
    host_config_key: str
