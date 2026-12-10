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
