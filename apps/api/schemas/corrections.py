"""Document correction request/response schemas (T-4.2)."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class CorrectionCreateRequest(BaseModel):
    """One immutable correction; ``value`` is validated per field type."""

    model_config = ConfigDict(extra="forbid")

    extraction_id: uuid.UUID
    field_name: str
    value: Any


class CorrectionOut(BaseModel):
    """One stored document correction."""

    id: uuid.UUID
    document_id: uuid.UUID
    extraction_id: uuid.UUID
    field_name: str
    before_value: Any = None
    after_value: Any = None
    created_by: uuid.UUID | None
    created_at: datetime
