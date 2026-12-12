"""Dashboard summary aggregates (T-5.1).

Every number is computed with aggregation SQL scoped to one tenant: the
caller passes the tenant resolved from the authenticated membership and
each statement also filters ``tenant_id`` explicitly, so the session's
RLS tenant context and the statement filter agree (defense in depth) and
another tenant's rows are invisible even if one layer is dropped. There
are no per-client or per-row Python loops over source rows: counts come
from ``GROUP BY`` aggregates, client readiness from a single
``GROUP BY client_id`` over a join to the template items, and processing
duration statistics from one aggregate query plus one offset lookup for
the nearest-rank p95.

Semantics, frozen against the domain models:

- ``documents.by_status`` carries every value of
  ``backend.domain.documents.models.DOCUMENT_STATUSES`` (0 when absent);
  ``awaiting_review`` is the ``REVIEW_REQUIRED`` count.
- Open exceptions are those not resolved or dismissed
  (``status NOT IN ('RESOLVED', 'DISMISSED')``); severities are the
  ``exceptions`` CHECK values, all present with 0 defaults.
- Overdue tasks are not completed or closed
  (``status NOT IN ('DONE', 'CANCELLED')``) with ``due_at`` before the
  summary instant; tasks without a due date are never overdue.
- Client readiness aggregates every checklist instance of a client
  (clients with no checklist are absent), counting only mandatory
  (``required``) template items; satisfied means RECEIVED, UNDER_REVIEW,
  ACCEPTED or WAIVED (see ``backend.domain.checklists.service``).
  ``percent_satisfied`` is ``round(satisfied / total, 4)`` or ``None``
  when the client has no mandatory items.
- Processing statistics cover ``SUCCEEDED`` runs that have both
  ``started_at`` and ``finished_at``; duration is
  ``finished_at - started_at`` in seconds. The p95 is nearest-rank:
  the value at rank ``ceil(0.95 * n)`` (1-based) of the ascending
  durations.
"""

import math
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from backend.domain.documents.models import DOCUMENT_STATUSES

__all__ = [
    "ClientReadiness",
    "DashboardSummary",
    "DocumentsSummary",
    "OpenExceptionsSummary",
    "ProcessingSummary",
    "get_dashboard_summary",
]

# The ``exceptions.severity`` CHECK constraint (migration 0018), in the
# order the response contract lists them.
EXCEPTION_SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")


class DocumentsSummary(BaseModel):
    """Document counts for the tenant, every status present."""

    total: int
    by_status: dict[str, int]


class OpenExceptionsSummary(BaseModel):
    """Open (not resolved/dismissed) exception counts by severity."""

    total: int
    by_severity: dict[str, int]


class ClientReadiness(BaseModel):
    """Mandatory-item readiness aggregated over one client's checklists."""

    client_id: uuid.UUID
    mandatory_total: int
    mandatory_satisfied: int
    percent_satisfied: float | None


class ProcessingSummary(BaseModel):
    """Duration statistics for succeeded runs with both timestamps."""

    runs_succeeded: int
    avg_duration_seconds: float | None
    p95_duration_seconds: float | None


class DashboardSummary(BaseModel):
    """The frozen ``GET /api/dashboard/summary`` response shape."""

    generated_at: datetime
    documents: DocumentsSummary
    awaiting_review: int
    open_exceptions: OpenExceptionsSummary
    overdue_tasks: int
    client_readiness: list[ClientReadiness]
    processing: ProcessingSummary


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


# Both call shapes execute the same text() statements; AsyncConnection is
# used by snapshot creation to run every query inside one REPEATABLE READ
# transaction (see snapshots._get_summary_repeatable_read).
SummarySession = AsyncSession | AsyncConnection


async def get_dashboard_summary(
    session: SummarySession,
    *,
    tenant_id: uuid.UUID,
    now: datetime | None = None,
    query_hook: Callable[[int], Awaitable[None]] | None = None,
) -> DashboardSummary:
    """Assemble the tenant dashboard summary as of ``now`` (default: now).

    ``query_hook`` (test seam only) is awaited with the 0-based query index
    after each aggregation, letting concurrency tests interleave a writer
    transaction between queries. Production callers leave it None.
    """
    _query_index = 0

    async def _after_query() -> None:
        nonlocal _query_index
        index = _query_index
        _query_index += 1
        if query_hook is not None:
            await query_hook(index)

    generated_at = _as_utc(now) if now is not None else datetime.now(UTC)
    tenant_param = str(tenant_id)

    by_status: dict[str, int] = dict.fromkeys(DOCUMENT_STATUSES, 0)
    status_rows = (
        (
            await session.execute(
                text(
                    "SELECT status, count(*)::bigint AS n FROM documents "
                    "WHERE tenant_id = :t GROUP BY status"
                ),
                {"t": tenant_param},
            )
        )
        .mappings()
        .all()
    )
    await _after_query()
    for row in status_rows:
        status = str(row["status"])
        if status in by_status:
            by_status[status] = int(row["n"])

    by_severity: dict[str, int] = dict.fromkeys(EXCEPTION_SEVERITIES, 0)
    severity_rows = (
        (
            await session.execute(
                text(
                    "SELECT severity, count(*)::bigint AS n FROM exceptions "
                    "WHERE tenant_id = :t "
                    "AND status NOT IN ('RESOLVED', 'DISMISSED') "
                    "GROUP BY severity"
                ),
                {"t": tenant_param},
            )
        )
        .mappings()
        .all()
    )
    await _after_query()
    for row in severity_rows:
        severity = str(row["severity"])
        if severity in by_severity:
            by_severity[severity] = int(row["n"])

    overdue_row = (
        (
            await session.execute(
                text(
                    "SELECT count(*)::bigint AS n FROM tasks "
                    "WHERE tenant_id = :t "
                    "AND status NOT IN ('DONE', 'CANCELLED') "
                    "AND due_at IS NOT NULL AND due_at < :now"
                ),
                {"t": tenant_param, "now": generated_at},
            )
        )
        .mappings()
        .one()
    )
    await _after_query()
    overdue_tasks = int(overdue_row["n"])

    readiness_rows = (
        (
            await session.execute(
                text(
                    "SELECT cc.client_id AS client_id, "
                    "COALESCE(SUM(CASE WHEN ti.required THEN 1 ELSE 0 END), 0)::bigint "
                    "AS mandatory_total, "
                    "COALESCE(SUM(CASE WHEN ti.required AND ci.status IN "
                    "('RECEIVED', 'UNDER_REVIEW', 'ACCEPTED', 'WAIVED') "
                    "THEN 1 ELSE 0 END), 0)::bigint AS mandatory_satisfied "
                    "FROM client_checklists cc "
                    "LEFT JOIN checklist_items ci "
                    "ON ci.tenant_id = cc.tenant_id AND ci.checklist_id = cc.id "
                    "LEFT JOIN checklist_template_items ti "
                    "ON ti.tenant_id = ci.tenant_id AND ti.id = ci.template_item_id "
                    "WHERE cc.tenant_id = :t "
                    "GROUP BY cc.client_id "
                    "ORDER BY cc.client_id ASC"
                ),
                {"t": tenant_param},
            )
        )
        .mappings()
        .all()
    )
    await _after_query()
    client_readiness: list[ClientReadiness] = []
    for row in readiness_rows:
        total = int(row["mandatory_total"])
        satisfied = int(row["mandatory_satisfied"])
        client_readiness.append(
            ClientReadiness(
                client_id=uuid.UUID(str(row["client_id"])),
                mandatory_total=total,
                mandatory_satisfied=satisfied,
                percent_satisfied=round(satisfied / total, 4) if total else None,
            )
        )

    processing_row = (
        (
            await session.execute(
                text(
                    "SELECT count(*)::bigint AS n, "
                    "AVG(EXTRACT(EPOCH FROM (finished_at - started_at)))::double precision "
                    "AS avg_seconds "
                    "FROM processing_runs "
                    "WHERE tenant_id = :t AND status = 'SUCCEEDED' "
                    "AND started_at IS NOT NULL AND finished_at IS NOT NULL"
                ),
                {"t": tenant_param},
            )
        )
        .mappings()
        .one()
    )
    await _after_query()
    runs_succeeded = int(processing_row["n"])
    avg_seconds_raw = processing_row["avg_seconds"]
    avg_seconds: float | None = float(avg_seconds_raw) if avg_seconds_raw is not None else None

    p95_seconds: float | None = None
    if runs_succeeded > 0:
        # Nearest-rank: rank = ceil(0.95 * n), 1-based (offset rank - 1).
        offset = math.ceil(0.95 * runs_succeeded) - 1
        p95_row = (
            (
                await session.execute(
                    text(
                        "SELECT EXTRACT(EPOCH FROM (finished_at - started_at))::double precision "
                        "AS duration_seconds "
                        "FROM processing_runs "
                        "WHERE tenant_id = :t AND status = 'SUCCEEDED' "
                        "AND started_at IS NOT NULL AND finished_at IS NOT NULL "
                        "ORDER BY (finished_at - started_at) ASC "
                        "LIMIT 1 OFFSET :offset"
                    ),
                    {"t": tenant_param, "offset": offset},
                )
            )
            .mappings()
            .first()
        )
        await _after_query()
        if p95_row is not None:
            p95_seconds = float(p95_row["duration_seconds"])

    return DashboardSummary(
        generated_at=generated_at,
        documents=DocumentsSummary(
            total=sum(by_status.values()),
            by_status=by_status,
        ),
        awaiting_review=by_status["REVIEW_REQUIRED"],
        open_exceptions=OpenExceptionsSummary(
            total=sum(by_severity.values()),
            by_severity=by_severity,
        ),
        overdue_tasks=overdue_tasks,
        client_readiness=client_readiness,
        processing=ProcessingSummary(
            runs_succeeded=runs_succeeded,
            avg_duration_seconds=avg_seconds,
            p95_duration_seconds=p95_seconds,
        ),
    )
