"""Document intake endpoint: secure multipart upload (SOP-001)."""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse

from apps.api.auth.dependencies import DbSession, SettingsDep, TenantContext, require
from apps.api.schemas.documents import DocumentOut, ReprocessOut
from backend.application.policies import Permission
from backend.application.services import documents as document_service
from backend.application.services.scanning import MalwareScanner, NoOpMalwareScanner
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.storage import StorageBackend, create_storage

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
    )
    return ReprocessOut(
        document=DocumentOut.model_validate(result["document"]),
        run_id=result["run_id"],
        run_status=result["run_status"],
    )
