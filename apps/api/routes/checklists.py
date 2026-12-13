"""Checklist endpoints (T-4.6, FR-013).

Thin routes over ``backend.domain.checklists.service``: permissions are
enforced here (MANAGE_CLIENTS for template/instance management, REVIEW or
UPLOAD for evidence links, REVIEW for item status and unlinking), the
service owns persistence, readiness computation and audit events.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from contracts.extraction.models import DocumentType
from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from apps.api.auth.dependencies import CurrentTenant, DbSession, TenantContext, require
from apps.api.schemas.common import Page
from backend.application.policies import Permission
from backend.domain.checklists.service import (
    ChecklistItemStatus,
    TemplateItemInput,
    create_template,
    delete_evidence,
    get_checklist,
    get_template,
    instantiate_checklist,
    link_evidence,
    list_checklists,
    list_templates,
    patch_item_status,
)
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/checklists", tags=["checklists"])

ManageClientsChecklists = Annotated[TenantContext, Depends(require(Permission.MANAGE_CLIENTS))]
ReviewChecklistItems = Annotated[TenantContext, Depends(require(Permission.REVIEW_DOCUMENTS))]

_VALID_DOCUMENT_TYPES = frozenset(document_type.value for document_type in DocumentType)


def _strip(value: Any) -> Any:
    """Strip surrounding whitespace, rejecting a value that is then blank."""
    if value is None or not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        raise ValueError("must not be blank")
    return stripped


def _validate_document_types(value: Any) -> Any:
    if not isinstance(value, list):
        return value
    for document_type in value:
        if not isinstance(document_type, str) or document_type not in _VALID_DOCUMENT_TYPES:
            raise ValueError(f"unknown document type: {document_type!r}")
    return value


def _require_checklist_read(context: TenantContext) -> None:
    """Template/instance reads: manage-clients or document reviewers."""
    if not (
        context.allows(Permission.MANAGE_CLIENTS) or context.allows(Permission.REVIEW_DOCUMENTS)
    ):
        raise AppError("FORBIDDEN", "Your role cannot view checklists.", status_code=403)


def _require_evidence_link(context: TenantContext) -> None:
    if not (
        context.allows(Permission.REVIEW_DOCUMENTS) or context.allows(Permission.UPLOAD_DOCUMENTS)
    ):
        raise AppError("FORBIDDEN", "Your role cannot link checklist evidence.", status_code=403)


# --- Schemas -----------------------------------------------------------------


class TemplateItemCreate(BaseModel):
    """One item of a new checklist template."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1)]
    document_types: list[str] = Field(default_factory=list)
    required: bool = True
    condition: str | None = None
    sequence: int | None = None

    _strip_fields = field_validator("name", "condition", mode="before")(_strip)
    _check_document_types = field_validator("document_types", mode="before")(
        _validate_document_types
    )


class TemplateCreateRequest(BaseModel):
    """Create a reusable checklist template with its items."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1)]
    description: str | None = None
    is_default: bool = False
    items: list[TemplateItemCreate] = Field(default_factory=list)

    _strip_name = field_validator("name", mode="before")(_strip)


class InstantiateRequest(BaseModel):
    """Instantiate a template for a client, optionally for one period."""

    model_config = ConfigDict(extra="forbid")

    template_id: uuid.UUID
    period_id: uuid.UUID | None = None


class PatchItemRequest(BaseModel):
    """Change one checklist item's status (waive_reason only for WAIVED)."""

    model_config = ConfigDict(extra="forbid")

    status: ChecklistItemStatus
    waive_reason: str | None = None


class EvidenceLinkRequest(BaseModel):
    """Link an existing document as evidence for a checklist item."""

    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID


class TemplateItemOut(BaseModel):
    """One template item as stored on a template."""

    id: uuid.UUID
    template_id: uuid.UUID
    name: str
    document_types: list[str]
    required: bool
    condition: str | None
    sequence: int
    created_at: datetime
    updated_at: datetime


class ChecklistTemplateOut(BaseModel):
    """A checklist template together with its items."""

    id: uuid.UUID
    name: str
    description: str | None
    is_default: bool
    created_at: datetime
    updated_at: datetime
    items: list[TemplateItemOut] = Field(default_factory=list)


class MandatoryMissingOut(BaseModel):
    """One required item that is not yet satisfied."""

    item_id: uuid.UUID
    name: str


class ReadinessOut(BaseModel):
    """Mandatory-item readiness summary for one checklist instance."""

    mandatory_total: int
    mandatory_satisfied: int
    mandatory_missing: list[MandatoryMissingOut]
    waived_count: int
    percent_satisfied: float | None


class ChecklistOut(BaseModel):
    """One client checklist instance with its readiness summary."""

    id: uuid.UUID
    client_id: uuid.UUID
    period_id: uuid.UUID | None
    template_id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    readiness: ReadinessOut


class EvidenceOut(BaseModel):
    """One document linked as evidence for a checklist item."""

    id: uuid.UUID
    checklist_id: uuid.UUID | None = None
    checklist_item_id: uuid.UUID
    document_id: uuid.UUID
    linked_by: uuid.UUID | None
    created_at: datetime
    item_status: str | None = None


class ChecklistItemEvidenceOut(BaseModel):
    """Nested evidence link inside a checklist item detail row."""

    id: uuid.UUID
    document_id: uuid.UUID
    linked_by: uuid.UUID | None
    created_at: datetime


class ChecklistItemOut(BaseModel):
    """One instance item merged with its template-item fields and evidence."""

    id: uuid.UUID
    checklist_id: uuid.UUID
    template_item_id: uuid.UUID
    status: str
    reviewed_by: uuid.UUID | None
    reviewed_at: datetime | None
    waived_reason: str | None
    created_at: datetime
    updated_at: datetime
    name: str
    required: bool
    document_types: list[str]
    condition: str | None
    sequence: int
    evidence_document_ids: list[uuid.UUID] = Field(default_factory=list)
    evidence: list[ChecklistItemEvidenceOut] = Field(default_factory=list)


class ChecklistDetailOut(ChecklistOut):
    """A checklist instance with merged items and its readiness block."""

    items: list[ChecklistItemOut] = Field(default_factory=list)


# --- Template routes -----------------------------------------------------------


@router.post("/templates", response_model=ChecklistTemplateOut, status_code=status.HTTP_201_CREATED)
async def create_checklist_template(
    payload: TemplateCreateRequest,
    session: DbSession,
    context: ManageClientsChecklists,
) -> ChecklistTemplateOut:
    record = await create_template(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        name=payload.name,
        description=payload.description,
        is_default=payload.is_default,
        items=[
            TemplateItemInput(
                name=item.name,
                document_types=item.document_types,
                required=item.required,
                condition=item.condition,
                sequence=item.sequence,
            )
            for item in payload.items
        ],
    )
    return ChecklistTemplateOut.model_validate(record)


@router.get("/templates", response_model=Page[ChecklistTemplateOut])
async def list_checklist_templates(
    session: DbSession,
    context: CurrentTenant,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
) -> Page[ChecklistTemplateOut]:
    _require_checklist_read(context)
    items, next_cursor = await list_templates(
        session, tenant_id=context.tenant_id, limit=limit, cursor=cursor
    )
    return Page[ChecklistTemplateOut](
        items=[ChecklistTemplateOut.model_validate(item) for item in items],
        next_cursor=next_cursor,
    )


@router.get("/templates/{template_id}", response_model=ChecklistTemplateOut)
async def get_checklist_template(
    template_id: uuid.UUID, session: DbSession, context: CurrentTenant
) -> ChecklistTemplateOut:
    _require_checklist_read(context)
    record = await get_template(session, tenant_id=context.tenant_id, template_id=template_id)
    return ChecklistTemplateOut.model_validate(record)


# --- Instance routes -----------------------------------------------------------


@router.post("/clients/{client_id}/instantiate", response_model=ChecklistDetailOut)
async def instantiate_client_checklist(
    client_id: uuid.UUID,
    payload: InstantiateRequest,
    session: DbSession,
    context: ManageClientsChecklists,
) -> ChecklistDetailOut | JSONResponse:
    record, created = await instantiate_checklist(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        client_id=client_id,
        template_id=payload.template_id,
        period_id=payload.period_id,
    )
    out = ChecklistDetailOut.model_validate(record)
    if created:
        return JSONResponse(
            status_code=status.HTTP_201_CREATED, content=out.model_dump(mode="json")
        )
    return out


@router.get("", response_model=Page[ChecklistOut])
async def list_client_checklists(
    session: DbSession,
    context: CurrentTenant,
    client_id: uuid.UUID | None = Query(default=None),
    period_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
) -> Page[ChecklistOut]:
    _require_checklist_read(context)
    items, next_cursor = await list_checklists(
        session,
        tenant_id=context.tenant_id,
        limit=limit,
        cursor=cursor,
        client_id=client_id,
        period_id=period_id,
    )
    return Page[ChecklistOut](
        items=[ChecklistOut.model_validate(item) for item in items],
        next_cursor=next_cursor,
    )


@router.get("/{checklist_id}", response_model=ChecklistDetailOut)
async def get_client_checklist(
    checklist_id: uuid.UUID, session: DbSession, context: CurrentTenant
) -> ChecklistDetailOut:
    _require_checklist_read(context)
    record = await get_checklist(session, tenant_id=context.tenant_id, checklist_id=checklist_id)
    return ChecklistDetailOut.model_validate(record)


@router.patch("/{checklist_id}/items/{item_id}", response_model=ChecklistItemOut)
async def patch_checklist_item(
    checklist_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: PatchItemRequest,
    session: DbSession,
    context: ReviewChecklistItems,
) -> ChecklistItemOut:
    record = await patch_item_status(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        actor_role=context.role,
        manager_can_approve=context.manager_can_approve,
        checklist_id=checklist_id,
        item_id=item_id,
        status=payload.status,
        waive_reason=payload.waive_reason,
    )
    return ChecklistItemOut.model_validate(record)


@router.post("/{checklist_id}/items/{item_id}/evidence", response_model=EvidenceOut)
async def link_checklist_evidence(
    checklist_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: EvidenceLinkRequest,
    session: DbSession,
    context: CurrentTenant,
) -> EvidenceOut | JSONResponse:
    _require_evidence_link(context)
    record, created = await link_evidence(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        checklist_id=checklist_id,
        item_id=item_id,
        document_id=payload.document_id,
    )
    out = EvidenceOut.model_validate(record)
    if created:
        return JSONResponse(
            status_code=status.HTTP_201_CREATED, content=out.model_dump(mode="json")
        )
    return out


@router.delete(
    "/{checklist_id}/items/{item_id}/evidence/{evidence_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_checklist_evidence(
    checklist_id: uuid.UUID,
    item_id: uuid.UUID,
    evidence_id: uuid.UUID,
    session: DbSession,
    context: ReviewChecklistItems,
) -> None:
    await delete_evidence(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        checklist_id=checklist_id,
        item_id=item_id,
        evidence_id=evidence_id,
    )
