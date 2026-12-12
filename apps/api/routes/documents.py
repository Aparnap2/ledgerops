"""Document intake endpoint: secure multipart upload (SOP-001)."""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse

from apps.api.auth.dependencies import (
    CurrentTenant,
    DbSession,
    SettingsDep,
    TenantContext,
    require,
)
from apps.api.schemas.common import Page
from apps.api.schemas.documents import (
    DocumentDetailOut,
    DocumentOut,
    ReprocessOut,
    VersionOut,
)
from backend.application.policies import Permission
from backend.application.services import audit
from backend.application.services import documents as document_service
from backend.application.services.scanning import MalwareScanner, NoOpMalwareScanner
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.errors import AppError
from backend.infrastructure.storage import S3Storage, StorageBackend, create_storage

router = APIRouter(prefix="/api/documents", tags=["documents"])

UploadDocuments = Annotated[TenantContext, Depends(require(Permission.UPLOAD_DOCUMENTS))]


def get_storage(settings: Annotated[Settings, Depends(get_settings)]) -> StorageBackend:
    return create_storage(settings)


def get_malware_scanner() -> MalwareScanner:
    return NoOpMalwareScanner()


StorageDep = Annotated[StorageBackend, Depends(get_storage)]
ScannerDep = Annotated[MalwareScanner, Depends(get_malware_scanner)]


async def _file_chunks(upload: UploadFile) -> AsyncIterator[bytes]:
    while True:
        chunk = await upload.read(64 * 1024)
        if not chunk:
            break
        yield chunk


@router.post("", status_code=201)
async def upload_document(
    request: Request,
    session: DbSession,
    context: UploadDocuments,
    storage: StorageDep,
    scanner: ScannerDep,
    settings: SettingsDep,
    client_id: Annotated[uuid.UUID, Form()],
    file: UploadFile = File(...),
    period_id: Annotated[uuid.UUID | None, Form()] = None,
    document_type: Annotated[str | None, Form()] = None,
) -> JSONResponse:
    outcome = await document_service.upload_document(
        session,
        storage=storage,
        scanner=scanner,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        client_id=client_id,
        period_id=period_id,
        document_type=document_type,
        filename=file.filename or "",
        stream=_file_chunks(file),
        idempotency_key=request.headers.get("Idempotency-Key"),
        max_bytes=settings.max_document_bytes,
    )
    if outcome.replay is not None:
        return JSONResponse(status_code=outcome.replay.status_code, content=outcome.replay.body)
    out = DocumentOut.model_validate(outcome.record)
    return JSONResponse(status_code=outcome.status_code, content=out.model_dump(mode="json"))


@router.post("/{document_id}/reprocess", response_model=ReprocessOut, status_code=201)
async def reprocess_document(
    document_id: uuid.UUID,
    session: DbSession,
    context: UploadDocuments,
) -> ReprocessOut:
    result = await document_service.reprocess_document(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        document_id=document_id,
        actor_role=context.role,
        manager_can_approve=context.manager_can_approve,
    )
    return ReprocessOut(
        document=DocumentOut.model_validate(result["document"]),
        run_id=result["run_id"],
        run_status=result["run_status"],
    )


def _require_document_read(context: TenantContext) -> None:
    """Firm-side inbox access: reviewers and client managers (not auditors/clients)."""
    if not (
        context.allows(Permission.REVIEW_DOCUMENTS) or context.allows(Permission.MANAGE_CLIENTS)
    ):
        raise AppError("FORBIDDEN", "Your role cannot view documents.", status_code=403)


@router.get("", response_model=Page[DocumentOut])
async def list_documents(
    session: DbSession,
    context: CurrentTenant,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
    client_id: uuid.UUID | None = Query(default=None),
    status: str | None = Query(default=None),
    document_type: str | None = Query(default=None),
    received_from: datetime | None = Query(default=None),
    received_to: datetime | None = Query(default=None),
) -> Page[DocumentOut]:
    _require_document_read(context)
    items, next_cursor = await document_service.list_documents(
        session,
        tenant_id=context.tenant_id,
        limit=limit,
        cursor=cursor,
        client_id=client_id,
        status=status,
        document_type=document_type,
        received_from=received_from,
        received_to=received_to,
    )
    return Page[DocumentOut](
        items=[DocumentOut.model_validate(item) for item in items],
        next_cursor=next_cursor,
    )


@router.get("/{document_id}", response_model=DocumentDetailOut)
async def get_document(
    document_id: uuid.UUID,
    session: DbSession,
    context: CurrentTenant,
) -> DocumentDetailOut:
    _require_document_read(context)
    bundle = await document_service.get_document_bundle(
        session, tenant_id=context.tenant_id, document_id=document_id
    )
    return DocumentDetailOut.model_validate(bundle)


@router.get("/{document_id}/versions", response_model=list[VersionOut])
async def list_document_versions(
    document_id: uuid.UUID,
    session: DbSession,
    context: CurrentTenant,
) -> list[VersionOut]:
    _require_document_read(context)
    versions = await document_service.list_versions(
        session, tenant_id=context.tenant_id, document_id=document_id
    )
    return [VersionOut.model_validate(version) for version in versions]


@router.get("/{document_id}/download")
async def download_document(
    document_id: uuid.UUID,
    session: DbSession,
    context: CurrentTenant,
    storage: StorageDep,
    inline: bool = Query(default=False),
) -> Response:
    _require_document_read(context)
    storage_key, mime_type, filename = await document_service.get_storage_key(
        session, tenant_id=context.tenant_id, document_id=document_id
    )
    await audit.record(
        session,
        tenant_id=context.tenant_id,
        actor_type="USER",
        actor_id=context.user_id,
        action="document.downloaded",
        resource_type="document",
        resource_id=document_id,
        after={"mime_type": mime_type},
    )

    if isinstance(storage, S3Storage):
        url = storage.presign_get(storage_key, expires_seconds=60)
        return RedirectResponse(url=url, status_code=307)

    safe_name = Path(filename).name or "document"
    quoted = quote(safe_name, safe="")
    disposition = "inline" if inline else "attachment"
    return StreamingResponse(
        storage.get_stream(storage_key),
        media_type=mime_type,
        headers={"Content-Disposition": f"{disposition}; filename*=UTF-8''{quoted}"},
    )
