"""Membership (team) request/response schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.application.policies import TenantRole


class MemberOut(BaseModel):
    membership_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    role: TenantRole
    status: str
    manager_can_approve: bool
    created_at: datetime


class InviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    full_name: str = Field(min_length=1, max_length=255)
    role: TenantRole = TenantRole.BOOKKEEPER

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if "@" not in cleaned:
            raise ValueError("must be an email address")
        return cleaned

    @field_validator("full_name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class MembershipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: TenantRole | None = None
    status: str | None = Field(default=None, pattern="^(ACTIVE|INVITED|SUSPENDED|REVOKED)$")
    manager_can_approve: bool | None = None


class InviteResult(BaseModel):
    membership_id: uuid.UUID
    user_id: uuid.UUID
    role: TenantRole
    status: str
