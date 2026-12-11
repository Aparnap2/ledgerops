"""Exception and task request/response schemas (T-3.5)."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.domain.exceptions.state_machine import ExceptionStatus, TaskStatus


def _strip(value: Any) -> Any:
    """Strip surrounding whitespace, rejecting a value that is then blank."""
    if value is None or not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        raise ValueError("must not be blank")
    return stripped


class ExceptionOut(BaseModel):
    """One review exception as returned by the exceptions API."""

    id: uuid.UUID
    document_id: uuid.UUID
    extraction_id: uuid.UUID
    validation_run_id: uuid.UUID
    code: str
    severity: str
    status: str
    field: str | None
    message: str
    evidence: dict[str, Any]
    assignee_id: uuid.UUID | None
    resolution_note: str | None
    created_at: datetime
    updated_at: datetime


class AuditEntryOut(BaseModel):
    """One audit-trail entry on an exception detail response."""

    actor_type: str
    actor_id: uuid.UUID | None
    action: str
    before_data: dict[str, Any] | None
    after_data: dict[str, Any] | None
    created_at: datetime


class ExceptionDetailOut(ExceptionOut):
    """An exception together with its audit trail."""

    audit_trail: list[AuditEntryOut]


class ExceptionPatchRequest(BaseModel):
    """Partial exception update: assignment and/or a status transition."""

    model_config = ConfigDict(extra="forbid")

    status: ExceptionStatus | None = None
    resolution_note: str | None = None
    assignee_id: uuid.UUID | None = None


class ResolveRequest(BaseModel):
    """Resolve an exception; the note is stored as the resolution note."""

    model_config = ConfigDict(extra="forbid")

    note: Annotated[str, Field(min_length=1)]

    _strip_note = field_validator("note", mode="before")(_strip)


class DismissRequest(BaseModel):
    """Dismiss an exception; the note is stored as the resolution note."""

    model_config = ConfigDict(extra="forbid")

    note: Annotated[str, Field(min_length=1)]

    _strip_note = field_validator("note", mode="before")(_strip)


class ReopenRequest(BaseModel):
    """Reopen a resolved/dismissed exception; the note is optional."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = None


class AssignRequest(BaseModel):
    """Assign an exception to a tenant member."""

    model_config = ConfigDict(extra="forbid")

    assignee_id: uuid.UUID


class TaskOut(BaseModel):
    """One tenant work task as returned by the tasks API."""

    id: uuid.UUID
    title: str
    description: str | None
    status: str
    assignee_id: uuid.UUID | None
    document_id: uuid.UUID | None
    exception_id: uuid.UUID | None
    due_at: datetime | None
    created_by: uuid.UUID | None
    cancelled_reason: str | None
    created_at: datetime
    updated_at: datetime


class TaskCreateRequest(BaseModel):
    """Create a task, optionally linked to a document and/or an exception."""

    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, Field(min_length=1)]
    description: str | None = None
    assignee_id: uuid.UUID | None = None
    document_id: uuid.UUID | None = None
    exception_id: uuid.UUID | None = None
    due_at: datetime | None = None

    _strip_title = field_validator("title", mode="before")(_strip)


class TaskPatchRequest(BaseModel):
    """Partial task update. ``cancelled_reason`` is only persisted when the
    patch also moves the task to ``CANCELLED``."""

    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, Field(min_length=1)] | None = None
    description: str | None = None
    status: TaskStatus | None = None
    assignee_id: uuid.UUID | None = None
    due_at: datetime | None = None
    cancelled_reason: str | None = None

    _strip_title = field_validator("title", mode="before")(_strip)
