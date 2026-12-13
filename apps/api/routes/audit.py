"""Audit-log search endpoint (T-5.3).

Read-only, tenant-scoped listing of ``audit_events`` behind
``Permission.VIEW_AUDIT_LOG``. Rows are ordered ``created_at DESC, id DESC``
and paged with a keyset cursor so pages stay stable when rows share a
timestamp. The cursor is opaque to clients: base64url(JSON
``{"created_at": <ISO datetime>, "id": <uuid>}``) of the last row returned.
"""

import base64
import binascii
import json
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import text

from apps.api.auth.dependencies import DbSession, TenantContext, require
from apps.api.schemas.common import Page
from backend.application.policies import Permission
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/audit", tags=["audit"])

ViewAuditLog = Annotated[TenantContext, Depends(require(Permission.VIEW_AUDIT_LOG))]

_COLUMNS = (
    "id, tenant_id, actor_type, actor_id, action, resource_type, resource_id, "
    "before_data, after_data, request_id, correlation_id, created_at"
)


class AuditEventOut(BaseModel):
    """One audit event as returned by the audit search API."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    actor_type: str
    actor_id: uuid.UUID | None
    action: str
    resource_type: str
    resource_id: uuid.UUID
    before_data: dict[str, Any] | None
    after_data: dict[str, Any] | None
    request_id: str | None
    correlation_id: str | None
    created_at: datetime


def _encode_cursor(created_at: datetime, row_id: uuid.UUID) -> str:
    payload = json.dumps(
        {"created_at": created_at.isoformat(), "id": str(row_id)},
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def _invalid_cursor() -> AppError:
    return AppError("VALIDATION_ERROR", "The pagination cursor is not valid.", status_code=422)


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padding = "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode((cursor + padding).encode("ascii")).decode("utf-8")
    except (ValueError, binascii.Error) as exc:
        raise _invalid_cursor() from exc

    created_text: str | None = None
    id_text: str | None = None
    try:
        decoded: object = json.loads(raw)
    except json.JSONDecodeError:
        decoded = None
    if isinstance(decoded, dict):
        created_value = decoded.get("created_at")
        id_value = decoded.get("id")
        if isinstance(created_value, str) and isinstance(id_value, str):
            created_text = created_value
            id_text = id_value
    if created_text is None or id_text is None:
        # Legacy pipe-separated payloads still issued by the shared
        # pagination helper remain readable; anything else is rejected.
        legacy_created, separator, legacy_id = raw.partition("|")
        if not separator:
            raise _invalid_cursor()
        created_text = legacy_created
        id_text = legacy_id
    try:
        return datetime.fromisoformat(created_text), uuid.UUID(id_text)
    except ValueError as exc:
        raise _invalid_cursor() from exc


@router.get("/events", response_model=Page[AuditEventOut])
async def list_audit_events(
    session: DbSession,
    context: ViewAuditLog,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    actor_id: uuid.UUID | None = Query(default=None),
    actor_type: str | None = Query(default=None),
    action: str | None = Query(default=None),
    resource_type: str | None = Query(default=None),
    resource_id: uuid.UUID | None = Query(default=None),
    from_ts: datetime | None = Query(default=None, alias="from"),
    to_ts: datetime | None = Query(default=None, alias="to"),
) -> Page[AuditEventOut]:
    """List this tenant's audit events, newest first, with optional filters.

    ``from`` is inclusive and ``to`` is exclusive, so adjacent windows
    neither overlap nor leave a gap.
    """
    # The explicit tenant filter mirrors the RLS tenant context applied by
    # the authentication dependency: defense in depth, never cross-tenant.
    sql = f"SELECT {_COLUMNS} FROM audit_events WHERE tenant_id = :tenant_id"  # noqa: S608
    params: dict[str, Any] = {"tenant_id": str(context.tenant_id), "limit": limit + 1}
    if actor_id is not None:
        sql += " AND actor_id = :actor_id"
        params["actor_id"] = str(actor_id)
    if actor_type is not None:
        sql += " AND actor_type = :actor_type"
        params["actor_type"] = actor_type
    if action is not None:
        sql += " AND action = :action"
        params["action"] = action
    if resource_type is not None:
        sql += " AND resource_type = :resource_type"
        params["resource_type"] = resource_type
    if resource_id is not None:
        sql += " AND resource_id = :resource_id"
        params["resource_id"] = str(resource_id)
    if from_ts is not None:
        sql += " AND created_at >= :from_ts"
        params["from_ts"] = from_ts
    if to_ts is not None:
        sql += " AND created_at < :to_ts"
        params["to_ts"] = to_ts
    if cursor is not None:
        cursor_at, cursor_id = _decode_cursor(cursor)
        sql += " AND (created_at, id) < (:cursor_at, :cursor_id)"
        params["cursor_at"] = cursor_at
        params["cursor_id"] = str(cursor_id)
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"

    rows = (await session.execute(text(sql), params)).mappings().all()
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = (
        _encode_cursor(page[-1]["created_at"], page[-1]["id"]) if has_more and page else None
    )
    return Page[AuditEventOut](
        items=[AuditEventOut.model_validate(dict(row)) for row in page],
        next_cursor=next_cursor,
    )
