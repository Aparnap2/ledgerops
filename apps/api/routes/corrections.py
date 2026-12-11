"""Document correction endpoint (T-4.2).

``POST /api/documents/{document_id}/corrections`` requires the
REVIEW_DOCUMENTS permission. The optional ``Idempotency-Key`` header is
claimed before the service runs and stored after it succeeds; the
correction service commits internally, so the tenant/user context is
restored before storing the completed response.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from apps.api.auth.dependencies import DbSession, TenantContext, require
from apps.api.idempotency import claim, store
from apps.api.schemas.corrections import CorrectionCreateRequest, CorrectionOut
from backend.application.policies import Permission
from backend.application.use_cases.corrections.service import create_correction
from backend.infrastructure.database.session import set_tenant_context, set_user_context

router = APIRouter(prefix="/api/documents", tags=["corrections"])

ReviewDocuments = Annotated[TenantContext, Depends(require(Permission.REVIEW_DOCUMENTS))]

OPERATION = "document.correction"


@router.post(
    "/{document_id}/corrections",
    response_model=CorrectionOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_document_correction(
    document_id: uuid.UUID,
    payload: CorrectionCreateRequest,
    request: Request,
    session: DbSession,
    context: ReviewDocuments,
) -> CorrectionOut | JSONResponse:
    replay = await claim(
        request,
        session,
        tenant_id=context.tenant_id,
        operation=OPERATION,
        payload={
            "document_id": str(document_id),
            "extraction_id": str(payload.extraction_id),
            "field_name": payload.field_name,
            "value": payload.value,
        },
    )
    if replay is not None:
        return JSONResponse(status_code=replay.status_code, content=replay.body)

    record = await create_correction(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        actor_role=context.role,
        document_id=document_id,
        extraction_id=payload.extraction_id,
        field_name=payload.field_name,
        value=payload.value,
    )
    out = CorrectionOut.model_validate(record)

    # The service commits (auto-resolve steps / document transition /
    # explicit commit), which drops the transaction-local tenant
    # context; restore it before completing the idempotency claim.
    await set_user_context(session, context.user_id)
    await set_tenant_context(session, context.tenant_id)
    await store(
        request,
        session,
        tenant_id=context.tenant_id,
        operation=OPERATION,
        status_code=status.HTTP_201_CREATED,
        body=out.model_dump(mode="json"),
    )
    await session.commit()
    return out
