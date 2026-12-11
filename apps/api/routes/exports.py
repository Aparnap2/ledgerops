"""Approval-gated export endpoints (T-4.4, FR-015/FR-017).

POST creates (or idempotently replays) an export of a document's approved
snapshot; GET reads one export row; GET download streams the stored
artifact. All routes are tenant-scoped through the authenticated membership
context; storage keys are tenant-scoped object keys, never public URLs.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from apps.api.auth.dependencies import DbSession, TenantContext, require
from apps.api.routes.documents import StorageDep, get_storage
from apps.api.schemas.exports import ExportCreateRequest, ExportOut
from backend.application.policies import Permission
from backend.application.services import audit
from backend.application.use_cases.exports import service as export_service
from backend.infrastructure.errors import AppError

__all__ = ["StorageDep", "get_storage", "router"]

router = APIRouter(tags=["exports"])

ExportDocuments = Annotated[TenantContext, Depends(require(Permission.EXPORT_DOCUMENTS))]
ReviewExports = Annotated[TenantContext, Depends(require(Permission.REVIEW_DOCUMENTS))]

_CONTENT_TYPES: dict[str, str] = {"CSV": "text/csv", "JSON": "application/json"}


@router.post("/api/documents/{document_id}/exports")
async def create_export(
    document_id: uuid.UUID,
    payload: ExportCreateRequest,
    request: Request,
    session: DbSession,
    context: ExportDocuments,
    storage: StorageDep,
) -> JSONResponse:
    idempotency_key = (request.headers.get("Idempotency-Key") or "").strip()
    if not idempotency_key:
        raise AppError(
            "VALIDATION_ERROR",
            "Idempotency-Key required.",
            status_code=422,
        )
    record, status_code = await export_service.create_export(
        session,
        storage=storage,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        actor_role=context.role,
        document_id=document_id,
        approval_id=payload.approval_id,
        export_format=payload.format,
        idempotency_key=idempotency_key,
    )
    out = ExportOut.model_validate(record)
    return JSONResponse(status_code=status_code, content=out.model_dump(mode="json"))


@router.get("/api/exports/{export_id}", response_model=ExportOut)
async def get_export(
    export_id: uuid.UUID,
    session: DbSession,
    context: ReviewExports,
) -> ExportOut:
    record = await export_service.load_export(
        session, tenant_id=context.tenant_id, export_id=export_id
    )
    return ExportOut.model_validate(record)


@router.get("/api/exports/{export_id}/download")
async def download_export(
    export_id: uuid.UUID,
    session: DbSession,
    context: ReviewExports,
    storage: StorageDep,
) -> Response:
    record = await export_service.load_export_for_download(
        session, tenant_id=context.tenant_id, export_id=export_id
    )
    await audit.record(
        session,
        tenant_id=context.tenant_id,
        actor_type="USER",
        actor_id=context.user_id,
        action="export.downloaded",
        resource_type="export",
        resource_id=export_id,
        after={"export_id": str(export_id), "format": record["export_format"]},
    )
    export_format = str(record["export_format"])
    extension = export_format.lower()
    media_type = _CONTENT_TYPES.get(export_format, "application/octet-stream")
    filename = f"document-{record['document_id']}-export.{extension}"
    return StreamingResponse(
        storage.get_stream(str(record["storage_key"])),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
