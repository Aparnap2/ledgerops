"""Metric snapshot persistence (T-5.2).

A snapshot freezes, for one tenant and one period, the dashboard
summary (``backend.application.metrics.dashboard`` serialized with
``model_dump(mode="json")``), the ROI inputs verbatim (decimal
strings, from ``RoiInputs``), and the ROI outputs (the JSON-safe form
of ``compute_roi``), so a pilot-vs-baseline comparison stays
reproducible after the fact.

Every query is tenant-scoped twice over: the session carries the
tenant context set by the auth dependency (RLS), and each statement
also filters ``tenant_id`` explicitly, so a cross-tenant id simply
does not exist and is reported as 404. Creation writes its
``metric_snapshot.created`` audit event in the caller's transaction,
mirroring the checklists service.

Snapshot consistency (D1 follow-up): the dashboard summary is computed
by several aggregate queries. Under READ COMMITTED each statement sees
its own committed state, so a snapshot could mix pre- and post-write
values. Creation therefore reads through a dedicated REPEATABLE READ
transaction (``_get_summary_repeatable_read``): every query observes the
single database snapshot taken at the first statement, and the frozen
row is inserted afterwards in the caller's transaction. The live
``GET /dashboard/summary`` endpoint keeps READ COMMITTED semantics --
it is a point-in-time display, not a frozen record.
"""

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from backend.application.metrics.dashboard import DashboardSummary, get_dashboard_summary
from backend.application.metrics.roi import (
    RoiInputs,
    compute_roi,
    inputs_to_jsonable,
    to_jsonable,
)
from backend.application.pagination import clamp_limit, decode_cursor, encode_cursor
from backend.application.services import audit
from backend.infrastructure.database.session import set_tenant_context
from backend.infrastructure.errors import AppError

__all__ = ["create_snapshot", "get_snapshot", "list_snapshots"]

SNAPSHOT_COLUMNS = (
    "id, tenant_id, period_start, period_end, metrics, roi, baseline, created_by, created_at"
)


def _not_found() -> AppError:
    return AppError("NOT_FOUND", "Metric snapshot not found.", status_code=404)


async def _fetchone(
    session: AsyncSession, sql: str, params: dict[str, Any]
) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row is not None else None


async def _fetchall(
    session: AsyncSession, sql: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    rows = (await session.execute(text(sql), params)).mappings().all()
    return [dict(row) for row in rows]


def _to_record(row: dict[str, Any]) -> dict[str, Any]:
    """Stored row plus a ``period`` sub-object mirroring the two dates."""
    return {
        **row,
        "period": {
            "period_start": row["period_start"],
            "period_end": row["period_end"],
        },
    }


async def _get_summary_repeatable_read(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    query_hook: Callable[[int], Awaitable[None]] | None = None,
) -> DashboardSummary:
    """Dashboard summary inside ONE repeatable-read transaction.

    Uses a dedicated connection from a short-lived engine built on the
    session bind's URL, so the caller's request transaction is untouched
    (and may itself be READ COMMITTED). ``SET TRANSACTION`` must be the
    first statement; tenant RLS context is transaction-local
    (``set_config(..., true)``). The read transaction commits (no writes)
    before returning; any error rolls it back.
    """
    engine = create_async_engine(
        cast(Any, session.get_bind()).url.render_as_string(hide_password=False)
    )
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            await set_tenant_context(cast(AsyncSession, conn), tenant_id)
            try:
                summary = await get_dashboard_summary(
                    conn, tenant_id=tenant_id, query_hook=query_hook
                )
            except BaseException:
                await conn.rollback()
                raise
            await conn.commit()
            return summary
    finally:
        await engine.dispose()


async def create_snapshot(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    period_start: date,
    period_end: date,
    inputs: RoiInputs,
) -> dict[str, Any]:
    """Freeze the current dashboard summary plus ROI inputs/outputs.

    Raises 422 when ``period_end`` precedes ``period_start`` (the
    table CHECK enforces the same rule at the database).
    """
    if period_end < period_start:
        raise AppError(
            "VALIDATION_ERROR",
            "period_end must be on or after period_start.",
            status_code=422,
        )

    summary = await _get_summary_repeatable_read(session, tenant_id=tenant_id)
    metrics = summary.model_dump(mode="json")
    roi = to_jsonable(compute_roi(inputs))
    baseline = inputs_to_jsonable(inputs)

    row = await _fetchone(
        session,
        f"INSERT INTO metric_snapshots "  # noqa: S608
        f"(tenant_id, period_start, period_end, metrics, roi, baseline, created_by) "
        f"VALUES (:t, :period_start, :period_end, CAST(:metrics AS jsonb), "
        f"CAST(:roi AS jsonb), CAST(:baseline AS jsonb), :actor) "
        f"RETURNING {SNAPSHOT_COLUMNS}",
        {
            "t": str(tenant_id),
            "period_start": period_start,
            "period_end": period_end,
            "metrics": json.dumps(metrics),
            "roi": json.dumps(roi),
            "baseline": json.dumps(baseline),
            "actor": str(actor_id),
        },
    )
    if row is None:  # pragma: no cover - INSERT ... RETURNING always yields a row
        raise AppError("INTERNAL_ERROR", "Metric snapshot creation failed.", status_code=500)
    snapshot_id = uuid.UUID(str(row["id"]))

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="metric_snapshot.created",
        resource_type="metric_snapshot",
        resource_id=snapshot_id,
        after={
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "capacity_value_cents": roi["capacity_value_cents"],
            "cash_savings_cents": roi["cash_savings_cents"],
            "monthly_benefit_cents": roi["monthly_benefit_cents"],
        },
    )
    return _to_record(row)


async def list_snapshots(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    limit: int,
    cursor: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    size = clamp_limit(limit)
    sql = f"SELECT {SNAPSHOT_COLUMNS} FROM metric_snapshots WHERE tenant_id = :t"  # noqa: S608
    params: dict[str, Any] = {"t": str(tenant_id), "limit": size + 1}
    if cursor:
        cursor_at, cursor_id = decode_cursor(cursor)
        sql += " AND (created_at, id) < (:cursor_at, :cursor_id)"
        params["cursor_at"] = cursor_at
        params["cursor_id"] = str(cursor_id)
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"

    rows = await _fetchall(session, sql, params)
    has_more = len(rows) > size
    page = rows[:size]
    items = [_to_record(row) for row in page]
    next_cursor = (
        encode_cursor(page[-1]["created_at"], page[-1]["id"]) if has_more and page else None
    )
    return items, next_cursor


async def get_snapshot(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    snapshot_id: uuid.UUID,
) -> dict[str, Any]:
    row = await _fetchone(
        session,
        f"SELECT {SNAPSHOT_COLUMNS} FROM metric_snapshots "  # noqa: S608
        "WHERE tenant_id = :t AND id = :snapshot",
        {"t": str(tenant_id), "snapshot": str(snapshot_id)},
    )
    if row is None:
        raise _not_found()
    return _to_record(row)
