"""Authentication endpoints. Tokens travel only in httpOnly cookies."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from apps.api.auth.cookies import (
    REFRESH_COOKIE,
    clear_auth_cookies,
    set_access_cookie,
    set_auth_cookies,
)
from apps.api.auth.dependencies import (
    CurrentPrincipal,
    CurrentTenant,
    DbSession,
    SettingsDep,
    assert_session_active,
)
from backend.application.policies import (
    TenantRole,
    allowed_permissions,
    coerce_role,
)
from backend.application.security.tokens import create_access_token
from backend.application.services import auth as auth_service
from backend.infrastructure.database.session import set_user_context
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    full_name: str


class SessionOut(BaseModel):
    user: UserOut
    access_expires_at: datetime


async def _load_user(session: DbSession, user_id: uuid.UUID) -> UserOut:
    await set_user_context(session, user_id)
    row = (
        await session.execute(
            text("SELECT id, email, full_name FROM users WHERE id = :id"),
            {"id": str(user_id)},
        )
    ).first()
    if row is None:
        raise AppError("USER_NOT_FOUND", "User not found.", status_code=401)
    return UserOut(id=row.id, email=row.email, full_name=row.full_name)


@router.post("/login", response_model=SessionOut)
async def login(
    payload: LoginRequest,
    response: Response,
    session: DbSession,
    settings: SettingsDep,
) -> SessionOut:
    result = await auth_service.login(
        session, settings, email=payload.email.strip().lower(), password=payload.password
    )
    set_auth_cookies(
        response,
        settings,
        access_token=result.access_token,
        access_expires_at=result.access_expires_at,
        refresh_token=result.refresh_token,
        refresh_expires_at=result.refresh_expires_at,
    )
    return SessionOut(
        user=await _load_user(session, result.user_id),
        access_expires_at=result.access_expires_at,
    )


@router.post("/refresh", response_model=SessionOut)
async def refresh(
    request: Request,
    response: Response,
    session: DbSession,
    settings: SettingsDep,
) -> SessionOut:
    presented = request.cookies.get(REFRESH_COOKIE)
    if not presented:
        raise AppError("MISSING_REFRESH_TOKEN", "No refresh token present.", status_code=401)

    result = await auth_service.refresh(session, settings, presented_token=presented)
    set_auth_cookies(
        response,
        settings,
        access_token=result.access_token,
        access_expires_at=result.access_expires_at,
        refresh_token=result.refresh_token,
        refresh_expires_at=result.refresh_expires_at,
    )
    return SessionOut(
        user=await _load_user(session, result.user_id),
        access_expires_at=result.access_expires_at,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    session: DbSession,
    principal: CurrentPrincipal,
    settings: SettingsDep,
) -> Response:
    await auth_service.logout(session, user_id=principal.user_id, session_id=principal.session_id)
    clear_auth_cookies(response, settings)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me", response_model=UserOut)
async def me(session: DbSession, principal: CurrentPrincipal) -> UserOut:
    await assert_session_active(session, principal)
    return await _load_user(session, principal.user_id)


class TenantSummary(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    role: TenantRole


class TenantSelection(BaseModel):
    tenant: TenantSummary
    role: TenantRole
    permissions: list[str]


class TenantSelectRequest(BaseModel):
    tenant_id: uuid.UUID


async def _memberships(session: DbSession, user_id: uuid.UUID) -> list[TenantSummary]:
    await set_user_context(session, user_id)
    rows = await session.execute(
        text(
            "SELECT t.id, t.name, t.slug, m.role "
            "FROM memberships m JOIN tenants t ON t.id = m.tenant_id "
            "WHERE m.user_id = :user_id AND m.status = 'ACTIVE' AND t.status = 'ACTIVE' "
            "ORDER BY t.name"
        ),
        {"user_id": str(user_id)},
    )
    return [
        TenantSummary(id=row.id, name=row.name, slug=row.slug, role=TenantRole(row.role))
        for row in rows
        if coerce_role(row.role) is not None
    ]


@router.get("/tenants", response_model=list[TenantSummary])
async def list_tenants(session: DbSession, principal: CurrentPrincipal) -> list[TenantSummary]:
    """Firms the caller may enter. Read from memberships, never from the token."""
    await assert_session_active(session, principal)
    return await _memberships(session, principal.user_id)


@router.post("/tenant", response_model=TenantSelection)
async def select_tenant(
    payload: TenantSelectRequest,
    response: Response,
    session: DbSession,
    principal: CurrentPrincipal,
    settings: SettingsDep,
) -> TenantSelection:
    """Switch firm. Membership and role are re-resolved before re-issuing access."""
    await assert_session_active(session, principal)
    available = {tenant.id: tenant for tenant in await _memberships(session, principal.user_id)}
    selected = available.get(payload.tenant_id)
    if selected is None:
        # Same response whether the firm does not exist or the caller is not a
        # member: membership is not disclosed.
        raise AppError("TENANT_FORBIDDEN", "You do not have access to that firm.", status_code=403)

    # Record the selection on the session so refreshed access tokens keep the
    # firm context. Membership itself is still re-resolved per request.
    await session.execute(
        text("UPDATE auth_sessions SET tenant_id = :tenant_id WHERE id = :session_id"),
        {"tenant_id": str(selected.id), "session_id": str(principal.session_id)},
    )

    access_token, access_expires_at = create_access_token(
        settings,
        user_id=principal.user_id,
        session_id=principal.session_id,
        tenant_id=selected.id,
        role=selected.role,
    )
    set_access_cookie(
        response, settings, access_token=access_token, access_expires_at=access_expires_at
    )

    return TenantSelection(
        tenant=selected,
        role=selected.role,
        permissions=sorted(permission.value for permission in allowed_permissions(selected.role)),
    )


@router.get("/tenant", response_model=TenantSelection)
async def current_tenant(session: DbSession, context: CurrentTenant) -> TenantSelection:
    """The firm in context, re-verified from the database on every call."""
    tenants = await _memberships(session, context.user_id)
    tenant = next((t for t in tenants if t.id == context.tenant_id), None)
    if tenant is None:
        raise AppError(
            "MEMBERSHIP_INACTIVE", "You no longer have access to this firm.", status_code=403
        )
    return TenantSelection(
        tenant=tenant,
        role=context.role,
        permissions=sorted(
            permission.value
            for permission in allowed_permissions(
                context.role, manager_can_approve=context.manager_can_approve
            )
        ),
    )
