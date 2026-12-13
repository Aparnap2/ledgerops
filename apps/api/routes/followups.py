"""Follow-up endpoints (T-4.7, SOP-007).

Thin routes over ``backend.domain.followups.service``: permissions are
enforced here (REVIEW_DOCUMENTS to draft and to record delivery /
response / closure callbacks, APPROVE_DOCUMENTS to approve and send),
the service owns the lifecycle, callback idempotency and audit events.
Reads require firm-side document access (MANAGE_CLIENTS or REVIEW).
"""

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from apps.api.auth.dependencies import CurrentTenant, DbSession, TenantContext, require
from apps.api.schemas.common import Page
from backend.application.policies import Permission
from backend.domain.followups.adapter import EmailAdapter, StubEmailAdapter
from backend.domain.followups.service import (
    FollowUpChannel,
    FollowUpStatus,
    approve_follow_up,
    close_follow_up,
    create_follow_up,
    get_follow_up,
    list_follow_ups,
    record_delivery,
    record_response,
    send_follow_up,
)
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/follow-ups", tags=["follow-ups"])

ReviewFollowUps = Annotated[TenantContext, Depends(require(Permission.REVIEW_DOCUMENTS))]
ApproveFollowUps = Annotated[TenantContext, Depends(require(Permission.APPROVE_DOCUMENTS))]


def get_follow_up_adapter() -> EmailAdapter:
    """Adapter seam for sends; the stub until a real provider is wired in."""
    return StubEmailAdapter()


FollowUpAdapter = Annotated[EmailAdapter, Depends(get_follow_up_adapter)]


def _require_follow_up_read(context: TenantContext) -> None:
    """Firm-side reads: manage-clients or document reviewers (mirrors checklists)."""
    if not (
        context.allows(Permission.MANAGE_CLIENTS) or context.allows(Permission.REVIEW_DOCUMENTS)
    ):
        raise AppError("FORBIDDEN", "Your role cannot view follow-ups.", status_code=403)


def _non_blank(value: Any) -> Any:
    """Reject blank strings but otherwise keep the supplied text verbatim."""
    if value is None or not isinstance(value, str):
        return value
    if not value.strip():
        raise ValueError("must not be blank")
    return value


def _stripped_id(value: Any) -> Any:
    """Strip a provider message id, rejecting a value that is then blank."""
    if value is None or not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        raise ValueError("must not be blank")
    return stripped


# --- Schemas -----------------------------------------------------------------


class FollowUpCreateRequest(BaseModel):
    """Draft a follow-up; subject/body are stored exactly as supplied."""

    model_config = ConfigDict(extra="forbid")

    client_id: uuid.UUID
    checklist_id: uuid.UUID | None = None
    checklist_item_id: uuid.UUID | None = None
    subject: Annotated[str, Field(min_length=1)]
    body: Annotated[str, Field(min_length=1)]
    channel: FollowUpChannel = FollowUpChannel.EMAIL

    _check_subject = field_validator("subject", "body", mode="before")(_non_blank)


class DeliveryRequest(BaseModel):
    """Provider delivery callback for one follow-up."""

    model_config = ConfigDict(extra="forbid")

    provider_message_id: Annotated[str, Field(min_length=1)]

    _check_provider_message_id = field_validator("provider_message_id", mode="before")(_stripped_id)


class ResponseRequest(BaseModel):
    """Provider response callback, optionally attaching a received document."""

    model_config = ConfigDict(extra="forbid")

    provider_message_id: Annotated[str, Field(min_length=1)]
    document_id: uuid.UUID | None = None

    _check_provider_message_id = field_validator("provider_message_id", mode="before")(_stripped_id)


class CloseRequest(BaseModel):
    """Close a follow-up against the document that satisfied it."""

    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID


class FollowUpOut(BaseModel):
    """One follow-up as stored."""

    id: uuid.UUID
    client_id: uuid.UUID
    checklist_id: uuid.UUID | None
    checklist_item_id: uuid.UUID | None
    subject: str
    body: str
    channel: str
    status: str
    created_by: uuid.UUID | None
    approved_by: uuid.UUID | None
    approved_at: datetime | None
    sent_at: datetime | None
    delivered_at: datetime | None
    responded_at: datetime | None
    closed_at: datetime | None
    closed_by_document_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class FollowUpEventOut(BaseModel):
    """One append-only follow-up event."""

    id: uuid.UUID
    follow_up_id: uuid.UUID
    event_type: str
    provider_message_id: str | None
    payload: dict[str, Any]
    created_at: datetime


class FollowUpDetailOut(FollowUpOut):
    """A follow-up together with its event history (oldest first)."""

    events: list[FollowUpEventOut] = Field(default_factory=list)


# --- Routes ------------------------------------------------------------------


@router.post("", response_model=FollowUpOut, status_code=status.HTTP_201_CREATED)
async def create_follow_up_endpoint(
    payload: FollowUpCreateRequest,
    session: DbSession,
    context: ReviewFollowUps,
) -> FollowUpOut:
    record = await create_follow_up(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        client_id=payload.client_id,
        checklist_id=payload.checklist_id,
        checklist_item_id=payload.checklist_item_id,
        subject=payload.subject,
        body=payload.body,
        channel=payload.channel.value,
    )
    return FollowUpOut.model_validate(record)


@router.get("", response_model=Page[FollowUpOut])
async def list_follow_up_endpoint(
    session: DbSession,
    context: CurrentTenant,
    client_id: uuid.UUID | None = Query(default=None),
    status_filter: FollowUpStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
) -> Page[FollowUpOut]:
    _require_follow_up_read(context)
    items, next_cursor = await list_follow_ups(
        session,
        tenant_id=context.tenant_id,
        limit=limit,
        cursor=cursor,
        client_id=client_id,
        status_filter=status_filter.value if status_filter is not None else None,
    )
    return Page[FollowUpOut](
        items=[FollowUpOut.model_validate(item) for item in items],
        next_cursor=next_cursor,
    )


@router.get("/{follow_up_id}", response_model=FollowUpDetailOut)
async def get_follow_up_endpoint(
    follow_up_id: uuid.UUID, session: DbSession, context: CurrentTenant
) -> FollowUpDetailOut:
    _require_follow_up_read(context)
    record: Mapping[str, Any] = await get_follow_up(
        session, tenant_id=context.tenant_id, follow_up_id=follow_up_id
    )
    return FollowUpDetailOut.model_validate(record)


@router.post("/{follow_up_id}/approve", response_model=FollowUpOut)
async def approve_follow_up_endpoint(
    follow_up_id: uuid.UUID,
    session: DbSession,
    context: ApproveFollowUps,
) -> FollowUpOut:
    record = await approve_follow_up(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        follow_up_id=follow_up_id,
    )
    return FollowUpOut.model_validate(record)


@router.post("/{follow_up_id}/send", response_model=FollowUpOut)
async def send_follow_up_endpoint(
    follow_up_id: uuid.UUID,
    session: DbSession,
    context: ApproveFollowUps,
    adapter: FollowUpAdapter,
) -> FollowUpOut:
    record = await send_follow_up(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        follow_up_id=follow_up_id,
        adapter=adapter,
    )
    return FollowUpOut.model_validate(record)


@router.post("/{follow_up_id}/delivery", response_model=FollowUpOut)
async def record_delivery_endpoint(
    follow_up_id: uuid.UUID,
    payload: DeliveryRequest,
    session: DbSession,
    context: ReviewFollowUps,
) -> FollowUpOut:
    record = await record_delivery(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        follow_up_id=follow_up_id,
        provider_message_id=payload.provider_message_id,
    )
    return FollowUpOut.model_validate(record)


@router.post("/{follow_up_id}/response", response_model=FollowUpOut)
async def record_response_endpoint(
    follow_up_id: uuid.UUID,
    payload: ResponseRequest,
    session: DbSession,
    context: ReviewFollowUps,
) -> FollowUpOut:
    record = await record_response(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        follow_up_id=follow_up_id,
        provider_message_id=payload.provider_message_id,
        document_id=payload.document_id,
    )
    return FollowUpOut.model_validate(record)


@router.post("/{follow_up_id}/close", response_model=FollowUpOut)
async def close_follow_up_endpoint(
    follow_up_id: uuid.UUID,
    payload: CloseRequest,
    session: DbSession,
    context: ReviewFollowUps,
) -> FollowUpOut:
    record = await close_follow_up(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        follow_up_id=follow_up_id,
        document_id=payload.document_id,
    )
    return FollowUpOut.model_validate(record)
