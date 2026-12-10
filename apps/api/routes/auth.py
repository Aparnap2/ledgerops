"""Authentication endpoints. Tokens travel only in httpOnly cookies."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from apps.api.auth.cookies import (
    REFRESH_COOKIE,
    clear_auth_cookies,
    set_auth_cookies,
)
from apps.api.auth.dependencies import CurrentPrincipal, DbSession, SettingsDep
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
    return await _load_user(session, principal.user_id)
