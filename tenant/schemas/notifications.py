"""Notification target request/response schemas. Secrets never leave the API."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from shared.web.schemas import ResponseModel

# Run outcomes, plus a workflow step waiting for an approval.
# "drift": a check run reported hosts that would change (tenant/services/drift.py)
Event = Literal["succeeded", "failed", "cancelled", "approval_pending", "drift"]


class NotificationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64)
    type: Literal["webhook", "slack", "email"]
    # Webhook / Slack URL. On update, None keeps the saved one.
    url: str | None = Field(None, max_length=2048)
    # HMAC key for webhooks. On update, None keeps the saved one, "" removes it.
    secret: str | None = Field(None, max_length=256)
    emails: list[EmailStr] = Field(default_factory=list, max_length=20)
    events: list[Event] = Field(default_factory=lambda: list[Event](["failed"]), min_length=1)
    # Play names; empty = every play
    plays: list[str] = Field(default_factory=list)
    enabled: bool = True


class NotificationOut(ResponseModel):
    name: str
    type: str
    # Host of the URL only: the full URL is a secret
    url_host: str = ""
    has_secret: bool = False
    emails: list[str] = []
    events: list[str] = []
    plays: list[str] = []
    enabled: bool = True
    # Latest delivery: "sent" | "failed", None until the first one
    last_status: Literal["sent", "failed"] | None = None
    last_error: str = ""
    last_attempt_at: datetime | None = None
    createdBy: str = ""
    createdAt: datetime | None = None
    updatedBy: str = ""
    updatedAt: datetime | None = None
