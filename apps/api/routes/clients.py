"""Client and accounting-period endpoints (tenant-scoped)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse

from apps.api.auth.dependencies import CurrentTenant, DbSession, TenantContext, require
from apps.api.idempotency import claim, store
from apps.api.schemas.clients import (
    ClientCreate,
    ClientOut,
    ClientUpdate,
    PeriodCreate,
    PeriodOut,
)
from apps.api.schemas.common import Page
from backend.application.policies import Permission
from backend.application.services import clients as client_service
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/clients", tags=["clients"])

ManageClients = Annotated[TenantContext, Depends(require(Permission.MANAGE_CLIENTS))]


def _require_client_read(context: TenantContext) -> None:
    """Firm staff who review documents may see clients; client-side roles may not."""
    if not (
        context.allows(Permission.MANAGE_CLIENTS) or context.allows(Permission.REVIEW_DOCUMENTS)
    ):
        raise AppError("FORBIDDEN", "Your role cannot view clients.", status_code=403)


@router.post("", response_model=ClientOut, status_code=status.HTTP_201_CREATED)
async def create_client(
    payload: ClientCreate,
    request: Request,
    session: DbSession,
    context: ManageClients,
) -> ClientOut | JSONResponse:
    replay = await claim(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="client.create",
        payload=payload.model_dump(mode="json"),
    )
    if replay is not None:
        return JSONResponse(status_code=replay.status_code, content=replay.body)

    record = await client_service.create(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        legal_name=payload.legal_name,
        display_name=payload.display_name,
        gstin=payload.gstin,
        email=payload.email,
        metadata=payload.metadata,
    )
    out = ClientOut.model_validate(record)
    await store(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="client.create",
        status_code=status.HTTP_201_CREATED,
        body=out.model_dump(mode="json"),
    )
    return out


@router.get("", response_model=Page[ClientOut])
async def list_clients(
    session: DbSession,
    context: CurrentTenant,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=255),
) -> Page[ClientOut]:
    _require_client_read(context)
    items, next_cursor = await client_service.list_clients(
        session, tenant_id=context.tenant_id, limit=limit, cursor=cursor, q=q
    )
    return Page[ClientOut](
        items=[ClientOut.model_validate(item) for item in items],
        next_cursor=next_cursor,
    )


@router.get("/{client_id}", response_model=ClientOut)
async def get_client(client_id: uuid.UUID, session: DbSession, context: CurrentTenant) -> ClientOut:
    _require_client_read(context)
    record = await client_service.get(session, tenant_id=context.tenant_id, client_id=client_id)
    return ClientOut.model_validate(record)


@router.patch("/{client_id}", response_model=ClientOut)
async def update_client(
    client_id: uuid.UUID,
    payload: ClientUpdate,
    request: Request,
    session: DbSession,
    context: ManageClients,
) -> ClientOut | JSONResponse:
    changes = payload.model_dump(exclude_unset=True, mode="json")
    replay = await claim(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="client.update",
        payload={"client_id": str(client_id), "changes": changes},
    )
    if replay is not None:
        return JSONResponse(status_code=replay.status_code, content=replay.body)

    record = await client_service.update(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        client_id=client_id,
        changes=changes,
    )
    out = ClientOut.model_validate(record)
    await store(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="client.update",
        status_code=status.HTTP_200_OK,
        body=out.model_dump(mode="json"),
    )
    return out


@router.delete("/{client_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_client(client_id: uuid.UUID, session: DbSession, context: ManageClients) -> None:
    await client_service.delete(
        session, tenant_id=context.tenant_id, actor_id=context.user_id, client_id=client_id
    )


@router.post(
    "/{client_id}/periods",
    response_model=PeriodOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_period(
    client_id: uuid.UUID,
    payload: PeriodCreate,
    request: Request,
    session: DbSession,
    context: ManageClients,
) -> PeriodOut | JSONResponse:
    replay = await claim(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="accounting_period.create",
        payload={
            "client_id": str(client_id),
            "period_start": payload.period_start.isoformat(),
            "period_end": payload.period_end.isoformat(),
        },
    )
    if replay is not None:
        return JSONResponse(status_code=replay.status_code, content=replay.body)

    record = await client_service.create_period(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        client_id=client_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
    )
    out = PeriodOut.model_validate(record)
    await store(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="accounting_period.create",
        status_code=status.HTTP_201_CREATED,
        body=out.model_dump(mode="json"),
    )
    return out


@router.get("/{client_id}/periods", response_model=Page[PeriodOut])
async def list_periods(
    client_id: uuid.UUID,
    session: DbSession,
    context: CurrentTenant,
    limit: int = Query(default=25, ge=1, le=100),
    cursor: str | None = Query(default=None),
) -> Page[PeriodOut]:
    _require_client_read(context)
    items, next_cursor = await client_service.list_periods(
        session,
        tenant_id=context.tenant_id,
        client_id=client_id,
        limit=limit,
        cursor=cursor,
    )
    return Page[PeriodOut](
        items=[PeriodOut.model_validate(item) for item in items],
        next_cursor=next_cursor,
    )
