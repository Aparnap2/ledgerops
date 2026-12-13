"""Keyset pagination helpers.

Ordering is always ``(created_at DESC, id DESC)`` so a cursor is stable even
when rows share a timestamp. The cursor is opaque to clients: it encodes the
last row's sort key as base64url.
"""

import base64
import binascii
import uuid
from datetime import datetime

from backend.infrastructure.errors import AppError

DEFAULT_LIMIT = 25
MAX_LIMIT = 100


def clamp_limit(limit: int) -> int:
    return max(1, min(limit, MAX_LIMIT))


def encode_cursor(created_at: datetime, row_id: uuid.UUID) -> str:
    raw = f"{created_at.isoformat()}|{row_id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    padding = "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(cursor + padding).decode("utf-8")
        created_at_text, _, id_text = raw.partition("|")
        return datetime.fromisoformat(created_at_text), uuid.UUID(id_text)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise AppError(
            "INVALID_CURSOR", "The pagination cursor is not valid.", status_code=400
        ) from exc
