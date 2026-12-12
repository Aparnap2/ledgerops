"""Review-bundle endpoint (T-4.1, spec section 11.1).

One tenant-scoped read returning the document, the version its latest
succeeded extraction belongs to, that extraction, the latest validation
run, all exceptions, prior corrections, and client/period context.
Internal storage keys are never selected, so they cannot leak. Reads
write no audit event.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.auth.dependencies import DbSession, TenantContext, require
from apps.api.schemas.documents import DocumentOut, VersionOut
from apps.api.schemas.exceptions import AuditEntryOut, ExceptionOut
from apps.api.schemas.review import (
    ClientSummaryOut,
    CorrectionOut,
    ExtractionOut,
    PeriodSummaryOut,
    ReviewBundleOut,
    ValidationOut,
)
from backend.application.policies import Permission
from backend.application.services.documents import DOCUMENT_COLUMNS, VERSION_COLUMNS
from backend.application.services.exceptions import EXCEPTION_COLUMNS
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/documents", tags=["documents"])

ReviewDocuments = Annotated[TenantContext, Depends(require(Permission.REVIEW_DOCUMENTS))]

_EXTRACTION_COLUMNS = (
    "id, document_version_id, provider, model_name, prompt_version, schema_version, "
    "processing_status, extracted_data, confidence_data, created_at"
)
_VALIDATION_COLUMNS = "id, rule_set_version, result, results, created_at"
_CORRECTION_COLUMNS = (
    "id, document_id, field_name, before_value, after_value, created_by, created_at"
)


async def _first(session: AsyncSession, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row is not None else None


async def _load_document(
    session: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> dict[str, Any]:
    row = await _first(
        session,
        f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE tenant_id = :t AND id = :d",  # noqa: S608
        {"t": str(tenant_id), "d": str(document_id)},
    )
    if row is None:
        raise AppError("NOT_FOUND", "Document not found.", status_code=404)
    return row


async def _latest_extraction(
    session: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> dict[str, Any] | None:
    return await _first(
        session,
        f"SELECT {_EXTRACTION_COLUMNS} FROM extractions "  # noqa: S608
        "WHERE tenant_id = :t AND document_id = :d AND processing_status = 'SUCCEEDED' "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        {"t": str(tenant_id), "d": str(document_id)},
    )


async def _load_version(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    version_id: uuid.UUID | None,
) -> dict[str, Any] | None:
    """The extraction's version when known, else the highest version number."""
    if version_id is not None:
        row = await _first(
            session,
            f"SELECT {VERSION_COLUMNS} FROM document_versions "  # noqa: S608
            "WHERE tenant_id = :t AND document_id = :d AND id = :v",
            {"t": str(tenant_id), "d": str(document_id), "v": str(version_id)},
        )
        if row is not None:
            return row
    return await _first(
        session,
        f"SELECT {VERSION_COLUMNS} FROM document_versions "  # noqa: S608
        "WHERE tenant_id = :t AND document_id = :d "
        "ORDER BY version_number DESC LIMIT 1",
        {"t": str(tenant_id), "d": str(document_id)},
    )


async def _latest_validation(
    session: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> dict[str, Any] | None:
    return await _first(
        session,
        f"SELECT {_VALIDATION_COLUMNS} FROM validation_runs "  # noqa: S608
        "WHERE tenant_id = :t AND document_id = :d "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        {"t": str(tenant_id), "d": str(document_id)},
    )


async def _load_exceptions(
    session: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(
                text(
                    f"SELECT {EXCEPTION_COLUMNS} FROM exceptions "  # noqa: S608
                    "WHERE tenant_id = :t AND document_id = :d "
                    "ORDER BY created_at DESC, id DESC"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .all()
    )
    return [dict(row) for row in rows]


async def _load_corrections(
    session: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Prior corrections, or [] until T-4.2 creates ``document_corrections``.

    Existence is probed via ``information_schema`` once per request so the
    bundle works unchanged before the migration lands (empty list) and
    after it (real rows). The probe honours the caller's privileges: the
    application role needs a SELECT grant on the table (as every other
    tenant table has) for the table to be visible here.
    """
    exists = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = current_schema() AND table_name = 'document_corrections' "
                "LIMIT 1"
            )
        )
    ).first()
    if exists is None:
        return []
    rows = (
        (
            await session.execute(
                text(
                    f"SELECT {_CORRECTION_COLUMNS} FROM document_corrections "  # noqa: S608
                    "WHERE tenant_id = :t AND document_id = :d "
                    "ORDER BY created_at DESC, id DESC"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .all()
    )
    return [dict(row) for row in rows]


async def _load_client(
    session: AsyncSession, *, tenant_id: uuid.UUID, client_id: uuid.UUID | None
) -> dict[str, Any] | None:
    if client_id is None:
        return None
    return await _first(
        session,
        "SELECT id, legal_name, display_name, gstin, email FROM clients "
        "WHERE tenant_id = :t AND id = :c",
        {"t": str(tenant_id), "c": str(client_id)},
    )


async def _load_period(
    session: AsyncSession, *, tenant_id: uuid.UUID, period_id: uuid.UUID | None
) -> dict[str, Any] | None:
    if period_id is None:
        return None
    return await _first(
        session,
        "SELECT id, period_start, period_end, status FROM accounting_periods "
        "WHERE tenant_id = :t AND id = :p",
        {"t": str(tenant_id), "p": str(period_id)},
    )


def _audit_public(row: Any) -> dict[str, Any]:
    """Audit row for the wire: internal storage keys never leave the API."""
    public = dict(row)
    for key in ("before_data", "after_data"):
        value = public.get(key)
        if isinstance(value, dict):
            public[key] = {k: v for k, v in value.items() if k != "storage_key"}
    return public


@router.get("/{document_id}/review-bundle", response_model=ReviewBundleOut)
async def get_review_bundle(
    document_id: uuid.UUID,
    session: DbSession,
    context: ReviewDocuments,
) -> ReviewBundleOut:
    """Assemble the review workspace bundle for one document.

    Cross-tenant and unknown ids both answer the same 404, so existence
    in another firm is never leaked.
    """
    tenant_id = context.tenant_id
    document = await _load_document(session, tenant_id=tenant_id, document_id=document_id)

    extraction_row = await _latest_extraction(session, tenant_id=tenant_id, document_id=document_id)
    extraction_version_id: uuid.UUID | None = None
    if extraction_row is not None and extraction_row.get("document_version_id") is not None:
        extraction_version_id = uuid.UUID(str(extraction_row["document_version_id"]))
    version_row = await _load_version(
        session,
        tenant_id=tenant_id,
        document_id=document_id,
        version_id=extraction_version_id,
    )
    validation_row = await _latest_validation(session, tenant_id=tenant_id, document_id=document_id)
    exception_rows = await _load_exceptions(session, tenant_id=tenant_id, document_id=document_id)
    correction_rows = await _load_corrections(session, tenant_id=tenant_id, document_id=document_id)
    client_row = await _load_client(
        session,
        tenant_id=tenant_id,
        client_id=document["client_id"],
    )
    period_row = await _load_period(
        session,
        tenant_id=tenant_id,
        period_id=document["period_id"],
    )
    audit_rows = (
        (
            await session.execute(
                text(
                    "SELECT actor_type, actor_id, action, before_data, after_data, created_at "
                    "FROM audit_events WHERE tenant_id = :t AND (resource_id = :rid "
                    "OR resource_id IN (SELECT id FROM exports WHERE tenant_id = :t AND document_id = :rid)) "
                    "ORDER BY created_at DESC, id DESC LIMIT 100"
                ),
                {"t": str(tenant_id), "rid": str(document_id)},
            )
        )
        .mappings()
        .all()
    )

    return ReviewBundleOut(
        document=DocumentOut.model_validate(document),
        version=VersionOut.model_validate(version_row) if version_row is not None else None,
        extraction=(
            ExtractionOut.model_validate(extraction_row) if extraction_row is not None else None
        ),
        validation=(
            ValidationOut.model_validate(validation_row) if validation_row is not None else None
        ),
        exceptions=[ExceptionOut.model_validate(row) for row in exception_rows],
        corrections=[CorrectionOut.model_validate(row) for row in correction_rows],
        audit_trail=[AuditEntryOut.model_validate(_audit_public(row)) for row in audit_rows],
        client=ClientSummaryOut.model_validate(client_row) if client_row is not None else None,
        period=PeriodSummaryOut.model_validate(period_row) if period_row is not None else None,
    )
