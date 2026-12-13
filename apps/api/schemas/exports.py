"""Export request/response schemas (T-4.4).

The wire field is ``export_format``, matching the ``exports`` table column.
"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class ExportCreateRequest(BaseModel):
    """Create an export of a document's approved snapshot."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["CSV", "JSON"]
    approval_id: uuid.UUID | None = None


class ExportOut(BaseModel):
    """One export job row as returned by the exports API."""

    model_config = ConfigDict(populate_by_name=True)

    id: uuid.UUID
    document_id: uuid.UUID
    approval_id: uuid.UUID
    export_format: Literal["CSV", "JSON"]
    status: str
    content_hash: str | None
    storage_key: str | None
    error: str | None
    created_at: datetime
    updated_at: datetime
