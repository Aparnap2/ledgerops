"""Approval decision request/response schemas (T-4.3)."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

ApprovalDecision = Literal["APPROVE", "REJECT", "RETURN"]


class ApprovalCreateRequest(BaseModel):
    """One human decision on the extraction the reviewer was looking at."""

    model_config = ConfigDict(extra="forbid")

    decision: ApprovalDecision
    comments: str | None = None
    expected_extraction_id: uuid.UUID


class ApprovalOut(BaseModel):
    """A recorded approval decision."""

    id: uuid.UUID
    document_id: uuid.UUID
    reviewer_id: uuid.UUID
    decision: str
    comments: str | None
    approved_data: dict[str, Any] | None
    extraction_id: uuid.UUID | None
    validation_run_id: uuid.UUID | None
    superseded_at: datetime | None
    created_at: datetime
