"""Human approval-decision endpoint (T-4.3).

POST /api/documents/{document_id}/approvals. The service owns the
decision guards (APPROVE_DOCUMENTS), the stale-extraction and blocking
checks, the snapshot and the status transition; this route adds the
document-read requirement and the Idempotency-Key claim/store around
it. Note the store must happen after the service returns: the service's
transition commits the claim + approval in its own transaction, so the
tenant context is restored before storing the completed response (the
same pattern the exceptions route uses after its committing service).
"""

import uuid

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.auth.dependencies import CurrentTenant, DbSession, TenantContext
from apps.api.idempotency import claim, store
from apps.api.routes.documents import _require_document_read
from apps.api.schemas.approvals import ApprovalCreateRequest, ApprovalOut
from backend.domain.approvals.service import create_approval
from backend.infrastructure.database.session import set_tenant_context, set_user_context

router = APIRouter(prefix="/api/documents", tags=["documents"])

_OPERATION = "document.approval"


async def _restore_context(session: AsyncSession, context: TenantContext) -> None:
    """Re-apply tenant/user context after the service-layer commit.

    ``set_config(..., true)`` is transaction-local, and the approval
    service commits via ``transition_document``, so the idempotency
    store below would run with no tenant context and RLS would hide the
    claim row.
    """
    await set_user_context(session, context.user_id)
    await set_tenant_context(session, context.tenant_id)


@router.post(
    "/{document_id}/approvals",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_document_approval(
    document_id: uuid.UUID,
    payload: ApprovalCreateRequest,
    request: Request,
    session: DbSession,
    context: CurrentTenant,
) -> ApprovalOut | JSONResponse:
    _require_document_read(context)
    replay = await claim(
        request,
        session,
        tenant_id=context.tenant_id,
        operation=_OPERATION,
        payload={
            "document_id": str(document_id),
            "decision": payload.decision,
            "expected_extraction_id": str(payload.expected_extraction_id),
        },
    )
    if replay is not None:
        return JSONResponse(status_code=replay.status_code, content=replay.body)

    record, status_code = await create_approval(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        actor_role=context.role,
        manager_can_approve=context.manager_can_approve,
        document_id=document_id,
        decision=payload.decision,
        comments=payload.comments,
        expected_extraction_id=payload.expected_extraction_id,
    )
    out = ApprovalOut.model_validate(record)
    await _restore_context(session, context)
    await store(
        request,
        session,
        tenant_id=context.tenant_id,
        operation=_OPERATION,
        status_code=status_code,
        body=out.model_dump(mode="json"),
    )
    return out
