"""Team membership endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from apps.api.auth.dependencies import DbSession, TenantContext, require
from apps.api.idempotency import claim, store
from apps.api.schemas.members import (
    InviteRequest,
    InviteResult,
    MemberOut,
    MembershipUpdate,
)
from backend.application.policies import Permission
from backend.application.services import members as member_service

router = APIRouter(prefix="/api/members", tags=["members"])

ManageUsers = Annotated[TenantContext, Depends(require(Permission.MANAGE_USERS))]


@router.get("", response_model=list[MemberOut])
async def list_members(session: DbSession, context: ManageUsers) -> list[MemberOut]:
    records = await member_service.list_members(session, tenant_id=context.tenant_id)
    return [MemberOut.model_validate(record) for record in records]


@router.post("/invite", response_model=InviteResult, status_code=status.HTTP_201_CREATED)
async def invite_member(
    payload: InviteRequest,
    request: Request,
    session: DbSession,
    context: ManageUsers,
) -> InviteResult | JSONResponse:
    replay = await claim(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="membership.invite",
        payload=payload.model_dump(mode="json"),
    )
    if replay is not None:
        return JSONResponse(status_code=replay.status_code, content=replay.body)

    record = await member_service.invite(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        email=payload.email,
        full_name=payload.full_name,
        role=payload.role,
    )
    out = InviteResult.model_validate(record)
    await store(
        request,
        session,
        tenant_id=context.tenant_id,
        operation="membership.invite",
        status_code=status.HTTP_201_CREATED,
        body=out.model_dump(mode="json"),
    )
    return out


@router.patch("/{user_id}", response_model=MemberOut)
async def update_member(
    user_id: uuid.UUID,
    payload: MembershipUpdate,
    session: DbSession,
    context: ManageUsers,
) -> MemberOut:
    changes = payload.model_dump(exclude_unset=True)
    record = await member_service.update_membership(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        actor_role=context.role,
        target_user_id=user_id,
        changes=changes,
    )
    return MemberOut.model_validate(record)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_member(user_id: uuid.UUID, session: DbSession, context: ManageUsers) -> None:
    await member_service.update_membership(
        session,
        tenant_id=context.tenant_id,
        actor_id=context.user_id,
        actor_role=context.role,
        target_user_id=user_id,
        changes={"status": "REVOKED"},
    )
