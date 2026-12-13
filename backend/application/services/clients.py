"""Client and accounting-period operations.

Every mutation writes an audit event in the same transaction. Reads are
RLS-scoped, so a client belonging to another firm simply does not exist and is
reported as 404 rather than 403 (existence is not disclosed).
"""

import json
import uuid
from collections.abc import Mapping
from datetime import date
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql import text

from backend.application.pagination import clamp_limit, decode_cursor, encode_cursor
from backend.application.services import audit
from backend.infrastructure.errors import AppError

CLIENT_COLUMNS = (
    "id, legal_name, display_name, gstin, email, status, metadata, created_at, updated_at"
)
PERIOD_COLUMNS = "id, client_id, period_start, period_end, status, created_at"


def _client_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "legal_name": row["legal_name"],
        "display_name": row["display_name"],
        "gstin": row["gstin"],
        "email": row["email"],
        "status": row["status"],
        "metadata": row["metadata"] or {},
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _period_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "client_id": row["client_id"],
        "period_start": row["period_start"],
        "period_end": row["period_end"],
        "status": row["status"],
        "created_at": row["created_at"],
    }


def _not_found(kind: str) -> AppError:
    return AppError("NOT_FOUND", f"{kind} not found.", status_code=404)


async def create(
    session: object,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    legal_name: str,
    display_name: str | None,
    gstin: str | None,
    email: str | None,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"INSERT INTO clients "  # noqa: S608 - constant column list
                    f"(tenant_id, legal_name, display_name, gstin, email, metadata) "
                    f"VALUES (:tenant_id, :legal_name, :display_name, :gstin, :email, "
                    f"        CAST(:metadata AS jsonb)) "
                    f"RETURNING {CLIENT_COLUMNS}"
                ),
                {
                    "tenant_id": str(tenant_id),
                    "legal_name": legal_name,
                    "display_name": display_name,
                    "gstin": gstin,
                    "email": email,
                    "metadata": json.dumps(metadata),
                },
            )
        )
        .mappings()
        .one()
    )

    record = _client_dict(row)
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="client.created",
        resource_type="client",
        resource_id=record["id"],
        after=record,
    )
    return record


async def list_clients(
    session: object,
    *,
    tenant_id: uuid.UUID,
    limit: int,
    cursor: str | None,
    q: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    size = clamp_limit(limit)
    sql = f"SELECT {CLIENT_COLUMNS} FROM clients WHERE tenant_id = :tenant_id"  # noqa: S608
    params: dict[str, Any] = {"tenant_id": str(tenant_id), "limit": size + 1}

    if q:
        # Server-side substring search over the identifying fields. Wildcards
        # in the needle are escaped so they match literally.
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params["q"] = f"%{escaped}%"
        sql += (
            " AND (legal_name ILIKE :q ESCAPE '\\'"
            " OR coalesce(display_name, '') ILIKE :q ESCAPE '\\'"
            " OR coalesce(gstin, '') ILIKE :q ESCAPE '\\'"
            " OR coalesce(email, '') ILIKE :q ESCAPE '\\')"
        )

    if cursor:
        created_at, row_id = decode_cursor(cursor)
        sql += " AND (created_at, id) < (:cursor_created, :cursor_id)"
        params["cursor_created"] = created_at
        params["cursor_id"] = str(row_id)

    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"
    rows = (await session.execute(text(sql), params)).mappings().all()  # type: ignore[attr-defined]

    has_more = len(rows) > size
    page = rows[:size]
    items = [_client_dict(row) for row in page]
    next_cursor = (
        encode_cursor(page[-1]["created_at"], page[-1]["id"]) if has_more and page else None
    )
    return items, next_cursor


async def get(session: object, *, tenant_id: uuid.UUID, client_id: uuid.UUID) -> dict[str, Any]:
    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {CLIENT_COLUMNS} FROM clients "  # noqa: S608 - constant column list
                    f"WHERE tenant_id = :tenant_id AND id = :client_id"
                ),
                {"tenant_id": str(tenant_id), "client_id": str(client_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise _not_found("Client")
    return _client_dict(row)


async def update(
    session: object,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    client_id: uuid.UUID,
    changes: Mapping[str, Any],
) -> dict[str, Any]:
    before = await get(session, tenant_id=tenant_id, client_id=client_id)

    assignments: list[str] = []
    params: dict[str, Any] = {"tenant_id": str(tenant_id), "client_id": str(client_id)}

    for field in ("legal_name", "display_name", "gstin", "email", "status"):
        if field in changes:
            assignments.append(f"{field} = :{field}")
            params[field] = changes[field]

    if "metadata" in changes:
        assignments.append("metadata = CAST(:metadata AS jsonb)")
        params["metadata"] = json.dumps(changes["metadata"])

    if not assignments:
        return before

    assignments.append("updated_at = now()")
    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"UPDATE clients SET {', '.join(assignments)} "  # noqa: S608 - whitelisted fields
                    f"WHERE tenant_id = :tenant_id AND id = :client_id "
                    f"RETURNING {CLIENT_COLUMNS}"
                ),
                params,
            )
        )
        .mappings()
        .one()
    )
    record = _client_dict(row)

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="client.updated",
        resource_type="client",
        resource_id=client_id,
        before=before,
        after=record,
    )
    return record


async def delete(
    session: object, *, tenant_id: uuid.UUID, actor_id: uuid.UUID, client_id: uuid.UUID
) -> None:
    before = await get(session, tenant_id=tenant_id, client_id=client_id)

    try:
        await session.execute(  # type: ignore[attr-defined]
            text("DELETE FROM clients WHERE tenant_id = :tenant_id AND id = :client_id"),
            {"tenant_id": str(tenant_id), "client_id": str(client_id)},
        )
    except IntegrityError as exc:
        raise AppError(
            "CLIENT_IN_USE",
            "This client has accounting periods and cannot be deleted.",
            status_code=409,
        ) from exc

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="client.deleted",
        resource_type="client",
        resource_id=client_id,
        before=before,
    )


async def create_period(
    session: object,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    client_id: uuid.UUID,
    period_start: date,
    period_end: date,
) -> dict[str, Any]:
    # Confirm the client exists in this tenant before inserting.
    await get(session, tenant_id=tenant_id, client_id=client_id)

    try:
        row = (
            (
                await session.execute(  # type: ignore[attr-defined]
                    text(
                        f"INSERT INTO accounting_periods "  # noqa: S608 - constant column list
                        f"(tenant_id, client_id, period_start, period_end) "
                        f"VALUES (:tenant_id, :client_id, :start, :end) "
                        f"RETURNING {PERIOD_COLUMNS}"
                    ),
                    {
                        "tenant_id": str(tenant_id),
                        "client_id": str(client_id),
                        "start": period_start,
                        "end": period_end,
                    },
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        raise AppError(
            "PERIOD_CONFLICT",
            "An identical accounting period already exists for this client.",
            status_code=409,
        ) from exc

    record = _period_dict(row)
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="accounting_period.created",
        resource_type="accounting_period",
        resource_id=record["id"],
        after=record,
    )
    return record


async def list_periods(
    session: object,
    *,
    tenant_id: uuid.UUID,
    client_id: uuid.UUID,
    limit: int,
    cursor: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    await get(session, tenant_id=tenant_id, client_id=client_id)

    size = clamp_limit(limit)
    sql = (
        f"SELECT {PERIOD_COLUMNS} FROM accounting_periods "  # noqa: S608
        f"WHERE tenant_id = :tenant_id AND client_id = :client_id"
    )
    params: dict[str, Any] = {
        "tenant_id": str(tenant_id),
        "client_id": str(client_id),
        "limit": size + 1,
    }
    if cursor:
        created_at, row_id = decode_cursor(cursor)
        sql += " AND (created_at, id) < (:cursor_created, :cursor_id)"
        params["cursor_created"] = created_at
        params["cursor_id"] = str(row_id)

    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"
    rows = (await session.execute(text(sql), params)).mappings().all()  # type: ignore[attr-defined]

    has_more = len(rows) > size
    page = rows[:size]
    items = [_period_dict(row) for row in page]
    next_cursor = (
        encode_cursor(page[-1]["created_at"], page[-1]["id"]) if has_more and page else None
    )
    return items, next_cursor
