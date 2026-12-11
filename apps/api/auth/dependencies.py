"""Authentication dependencies: resolve the caller from the access token."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.auth.cookies import ACCESS_COOKIE
from backend.application.policies import Permission, TenantRole, coerce_role, has_permission
from backend.application.security.tokens import TokenError, decode_access_token
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.session import (
    get_db_session,
    set_tenant_context,
    set_user_context,
)
from backend.infrastructure.errors import AppError

DbSession = Annotated[AsyncSession, Depends(get_db_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


@dataclass(frozen=True)
class Principal:
    """Who is calling. Never trusted from the request body."""

    user_id: uuid.UUID
    session_id: uuid.UUID
    tenant_id: uuid.UUID | None
    role: str | None


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value:
        return value.strip()
    return None


def _token_from(request: Request) -> str | None:
    return request.cookies.get(ACCESS_COOKIE) or _bearer(request)


async def get_principal(request: Request, settings: SettingsDep) -> Principal:
    token = _token_from(request)
    if token is None:
        raise AppError("UNAUTHENTICATED", "Authentication required.", status_code=401)

    try:
        claims = decode_access_token(settings, token)
        return Principal(
            user_id=uuid.UUID(claims["sub"]),
            session_id=uuid.UUID(claims["sid"]),
            tenant_id=uuid.UUID(claims["tid"]) if claims.get("tid") else None,
            role=claims.get("role"),
        )
    except (TokenError, KeyError, ValueError) as exc:
        raise AppError(
            "INVALID_TOKEN", "Session is not valid. Sign in again.", status_code=401
        ) from exc


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


@dataclass(frozen=True)
class TenantContext:
    """Resolved per request from the database, never from token claims alone."""

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: TenantRole
    manager_can_approve: bool

    def allows(self, permission: Permission) -> bool:
        return has_permission(self.role, permission, manager_can_approve=self.manager_can_approve)


async def assert_session_active(session: AsyncSession, principal: Principal) -> None:
    """Reject access tokens whose auth session has been revoked (logout,
    admin revocation, reuse-detection cascade). The JWT alone is not proof
    of a live session: without this check a logged-out token stays usable
    until expiry."""
    await set_user_context(session, principal.user_id)
    row = (
        await session.execute(
            text("SELECT revoked_at FROM auth_sessions WHERE id = :sid AND user_id = :uid"),
            {"sid": str(principal.session_id), "uid": str(principal.user_id)},
        )
    ).first()
    if row is None or row.revoked_at is not None:
        raise AppError(
            "SESSION_REVOKED",
            "This session is no longer valid. Sign in again.",
            status_code=401,
        )


async def _resolve_membership(
    session: AsyncSession, user_id: uuid.UUID, tenant_id: uuid.UUID
) -> tuple[str, bool] | None:
    """Return (role, manager_can_approve) for an ACTIVE membership, else None."""
    await set_user_context(session, user_id)
    row = (
        await session.execute(
            text(
                "SELECT role, manager_can_approve FROM memberships "
                "WHERE tenant_id = :tenant_id AND user_id = :user_id AND status = 'ACTIVE'"
            ),
            {"tenant_id": str(tenant_id), "user_id": str(user_id)},
        )
    ).first()
    if row is None:
        return None
    return str(row.role), bool(row.manager_can_approve)


async def get_tenant_context(principal: CurrentPrincipal, session: DbSession) -> TenantContext:
    """Re-verify membership on every request, then scope the transaction."""
    if principal.tenant_id is None:
        raise AppError(
            "TENANT_REQUIRED", "Select a firm before calling this endpoint.", status_code=400
        )

    await assert_session_active(session, principal)

    resolved = await _resolve_membership(session, principal.user_id, principal.tenant_id)
    if resolved is None:
        raise AppError(
            "MEMBERSHIP_INACTIVE",
            "You no longer have access to this firm.",
            status_code=403,
        )

    raw_role, manager_can_approve = resolved
    role = coerce_role(raw_role)
    if role is None:
        raise AppError("ROLE_INVALID", "Your role is not recognised.", status_code=403)

    await set_tenant_context(session, principal.tenant_id)
    return TenantContext(
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        role=role,
        manager_can_approve=manager_can_approve,
    )


def require(permission: Permission) -> Callable[..., Awaitable[TenantContext]]:
    async def dependency(
        context: Annotated[TenantContext, Depends(get_tenant_context)],
    ) -> TenantContext:
        if not context.allows(permission):
            raise AppError(
                "FORBIDDEN",
                f"Your role does not allow {permission.value}.",
                status_code=403,
            )
        return context

    return dependency


CurrentTenant = Annotated[TenantContext, Depends(get_tenant_context)]
