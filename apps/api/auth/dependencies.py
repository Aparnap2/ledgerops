"""Authentication dependencies: resolve the caller from the access token."""

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.auth.cookies import ACCESS_COOKIE
from backend.application.security.tokens import TokenError, decode_access_token
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.session import get_db_session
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
