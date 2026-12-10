"""Client and accounting-period request/response schemas."""

import uuid
from datetime import date, datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

GSTIN = Annotated[str, Field(min_length=15, max_length=15)]


def _normalise_gstin(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    cleaned = value.strip().upper()
    if not cleaned:
        return None
    if len(cleaned) != 15 or not cleaned.isalnum():
        raise ValueError("GSTIN must be 15 alphanumeric characters")
    return cleaned


def _strip(value: Any) -> Any:
    if value is None or not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        raise ValueError("must not be blank")
    return stripped


class ClientCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    legal_name: str = Field(min_length=1, max_length=255)
    display_name: str | None = Field(default=None, max_length=255)
    gstin: GSTIN | None = None
    email: str | None = Field(default=None, max_length=320)
    metadata: dict[str, Any] = Field(default_factory=dict)

    _strip_names = field_validator("legal_name", "display_name", mode="before")(_strip)
    _gstin = field_validator("gstin", mode="before")(_normalise_gstin)


class ClientUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    legal_name: str | None = Field(default=None, min_length=1, max_length=255)
    display_name: str | None = Field(default=None, max_length=255)
    gstin: GSTIN | None = None
    email: str | None = Field(default=None, max_length=320)
    status: str | None = Field(default=None, pattern="^(ACTIVE|INACTIVE|ARCHIVED)$")
    metadata: dict[str, Any] | None = None

    _strip_names = field_validator("legal_name", "display_name", mode="before")(_strip)
    _gstin = field_validator("gstin", mode="before")(_normalise_gstin)


class ClientOut(BaseModel):
    id: uuid.UUID
    legal_name: str
    display_name: str | None
    gstin: str | None
    email: str | None
    status: str
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class PeriodCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period_start: date
    period_end: date

    @field_validator("period_end")
    @classmethod
    def _after_start(cls, value: date, info: Any) -> date:
        start = info.data.get("period_start")
        if start is not None and value < start:
            raise ValueError("period_end must not be before period_start")
        return value


class PeriodOut(BaseModel):
    id: uuid.UUID
    client_id: uuid.UUID
    period_start: date
    period_end: date
    status: str
    created_at: datetime
