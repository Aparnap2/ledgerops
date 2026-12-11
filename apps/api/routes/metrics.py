"""Metric snapshot endpoints (T-5.2).

Thin routes over ``backend.application.metrics.snapshots``: creation
requires ``MANAGE_FIRM`` (OWNER/ADMIN only — a bookkeeper gets 403),
reads require ``REVIEW_DOCUMENTS`` (bookkeepers and above). The
tenant comes only from the authenticated membership context — never
from the request — and the service re-filters every statement by
that tenant id, so another tenant's snapshot is a 404.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Self

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from apps.api.auth.dependencies import DbSession, TenantContext, require
from apps.api.schemas.common import Page
from backend.application.metrics.roi import RoiInputs
from backend.application.metrics.snapshots import (
    create_snapshot,
    get_snapshot,
    list_snapshots,
)
from backend.application.policies import Permission
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/metrics", tags=["metrics"])

ManageFirm = Annotated[TenantContext, Depends(require(Permission.MANAGE_FIRM))]
ReviewMetrics = Annotated[TenantContext, Depends(require(Permission.REVIEW_DOCUMENTS))]


def _decimal_string(value: Any) -> Any:
    """Accept a Decimal/int/decimal string; floats and non-finite values 422.

    Minutes travel as decimal strings on the wire so no binary float
    ever enters the ROI math.
    """
    if isinstance(value, bool):
        raise ValueError("must be a decimal string, not a boolean")
    if isinstance(value, float):
        raise ValueError("must be a decimal string, not a number")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("must not be blank")
        try:
            parsed = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"must be a decimal string: {value!r}") from exc
        if not parsed.is_finite():
            raise ValueError("must be a finite decimal")
        return parsed
    return value


# --- Schemas -----------------------------------------------------------------


class MetricSnapshotCreateRequest(BaseModel):
    """Period plus baseline/pilot ROI inputs (minutes as decimal strings)."""

    model_config = ConfigDict(extra="forbid")

    period_start: date
    period_end: date
    baseline_minutes_per_doc: Annotated[Decimal, Field(ge=Decimal("0"))]
    pilot_minutes_per_doc: Annotated[Decimal, Field(ge=Decimal("0"))]
    monthly_volume: Annotated[int, Field(ge=0)]
    labor_cents_per_hour: Annotated[int, Field(ge=0)]
    recurring_software_cost_cents: Annotated[int, Field(ge=0)]
    implementation_cost_cents: Annotated[int, Field(ge=0)] = 0
    avoided_rework_cents: Annotated[int, Field(ge=0)] = 0
    overtime_avoided_cents: Annotated[int, Field(ge=0)] = 0

    _coerce_minutes = field_validator(
        "baseline_minutes_per_doc", "pilot_minutes_per_doc", mode="before"
    )(_decimal_string)

    @model_validator(mode="after")
    def _check_period(self) -> Self:
        if self.period_end < self.period_start:
            raise ValueError("period_end must be on or after period_start")
        return self


class SnapshotPeriodOut(BaseModel):
    """The snapshot's reporting period."""

    period_start: date
    period_end: date


class MetricSnapshotOut(BaseModel):
    """One frozen metric snapshot as stored."""

    id: uuid.UUID
    period_start: date
    period_end: date
    period: SnapshotPeriodOut
    metrics: dict[str, Any]
    roi: dict[str, Any]
    baseline: dict[str, Any]
    created_by: uuid.UUID | None = None
    created_at: datetime


def _roi_inputs(payload: MetricSnapshotCreateRequest) -> RoiInputs:
    try:
        return RoiInputs(
            baseline_minutes_per_doc=payload.baseline_minutes_per_doc,
            pilot_minutes_per_doc=payload.pilot_minutes_per_doc,
            monthly_volume=payload.monthly_volume,
            labor_cents_per_hour=payload.labor_cents_per_hour,
            recurring_software_cost_cents=payload.recurring_software_cost_cents,
            implementation_cost_cents=payload.implementation_cost_cents,
            avoided_rework_cents=payload.avoided_rework_cents,
            overtime_avoided_cents=payload.overtime_avoided_cents,
        )
    except (TypeError, ValueError) as exc:
        raise AppError("VALIDATION_ERROR", str(exc), status_code=422) from exc


# --- Routes ------------------------------------------------------------------


@router.post("/snapshots", response_model=MetricSnapshotOut, status_code=status.HTTP_201_CREATED)
async def create_metric_snapshot(
    payload: MetricSnapshotCreateRequest,
    session: DbSession,
    context: ManageFirm,
) -> MetricSnapshotOut:
    record = await create_snapshot(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
        inputs=_roi_inputs(payload),
    )
    return MetricSnapshotOut.model_validate(record)


@router.get("/snapshots", response_model=Page[MetricSnapshotOut])
async def list_metric_snapshots(
    session: DbSession,
    context: ReviewMetrics,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
) -> Page[MetricSnapshotOut]:
    items, next_cursor = await list_snapshots(
        session, tenant_id=context.tenant_id, limit=limit, cursor=cursor
    )
    return Page[MetricSnapshotOut](
        items=[MetricSnapshotOut.model_validate(item) for item in items],
        next_cursor=next_cursor,
    )


@router.get("/snapshots/{snapshot_id}", response_model=MetricSnapshotOut)
async def get_metric_snapshot(
    snapshot_id: uuid.UUID,
    session: DbSession,
    context: ReviewMetrics,
) -> MetricSnapshotOut:
    record = await get_snapshot(session, tenant_id=context.tenant_id, snapshot_id=snapshot_id)
    return MetricSnapshotOut.model_validate(record)
