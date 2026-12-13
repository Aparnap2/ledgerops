"""Review-bundle response schemas (T-4.1)."""

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

from apps.api.schemas.documents import DocumentOut, VersionOut
from apps.api.schemas.exceptions import AuditEntryOut, ExceptionOut


class ExtractionOut(BaseModel):
    """Latest succeeded extraction for the document under review."""

    id: uuid.UUID
    provider: str
    model_name: str | None
    prompt_version: str | None
    schema_version: str
    processing_status: str
    extracted_data: dict[str, Any]
    confidence_data: dict[str, Any]
    created_at: datetime


class ValidationOut(BaseModel):
    """Latest validation run for the document under review."""

    id: uuid.UUID
    rule_set_version: str
    result: str
    results: dict[str, Any]
    created_at: datetime


class CorrectionOut(BaseModel):
    """One prior field correction (table arrives with T-4.2)."""

    id: uuid.UUID
    document_id: uuid.UUID
    field_name: str
    before_value: Any
    after_value: Any
    created_by: uuid.UUID | None
    created_at: datetime


class ClientSummaryOut(BaseModel):
    """Client context for the review workspace (no tenant-internal fields)."""

    id: uuid.UUID
    legal_name: str
    display_name: str | None
    gstin: str | None
    email: str | None


class PeriodSummaryOut(BaseModel):
    """Accounting-period context for the review workspace."""

    id: uuid.UUID
    period_start: date
    period_end: date
    status: str


class ReviewBundleOut(BaseModel):
    """Everything the review workspace needs in one read (spec section 11.1)."""

    document: DocumentOut
    version: VersionOut | None
    extraction: ExtractionOut | None
    validation: ValidationOut | None
    exceptions: list[ExceptionOut]
    corrections: list[CorrectionOut]
    audit_trail: list[AuditEntryOut]
    client: ClientSummaryOut | None
    period: PeriodSummaryOut | None
