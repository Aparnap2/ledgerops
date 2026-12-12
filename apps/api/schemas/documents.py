"""Document response schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel


class DocumentOut(BaseModel):
    id: uuid.UUID
    client_id: uuid.UUID | None
    period_id: uuid.UUID | None
    document_type: str | None
    status: str
    original_filename: str
    mime_type: str
    sha256: str
    file_size_bytes: int
    received_at: datetime
    source_channel: str
    created_at: datetime
    updated_at: datetime
    duplicate: bool = False


class ReprocessOut(BaseModel):
    document: DocumentOut
    run_id: uuid.UUID
    run_status: str


class VersionOut(BaseModel):
    id: uuid.UUID
    version_number: int
    sha256: str
    created_at: datetime
    created_by: uuid.UUID | None


class RunOut(BaseModel):
    id: uuid.UUID
    document_version_id: uuid.UUID
    status: str
    correlation_id: str | None
    error_type: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class DocumentDetailOut(DocumentOut):
    versions: list[VersionOut]
    latest_run: RunOut | None
