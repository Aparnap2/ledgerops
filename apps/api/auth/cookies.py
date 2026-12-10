"""httpOnly cookie transport for access and refresh tokens.

No token value is ever placed in a response body or in browser-readable
storage. The refresh cookie is scoped to the auth route so it is not attached
to ordinary API requests.
"""

from datetime import datetime

from fastapi import Response

from backend.infrastructure.config import Settings

ACCESS_COOKIE = "lo_access"
REFRESH_COOKIE = "lo_refresh"
REFRESH_COOKIE_PATH = "/api/auth"


def _secure(settings: Settings) -> bool:
    return settings.cookie_secure


def set_access_cookie(
    response: Response,
    settings: Settings,
    *,
    access_token: str,
    access_expires_at: datetime,
) -> None:
    response.set_cookie(
        ACCESS_COOKIE,
        access_token,
        path="/",
        httponly=True,
        secure=_secure(settings),
        samesite="lax",
        expires=access_expires_at,
        domain=settings.cookie_domain,
    )


def set_auth_cookies(
    response: Response,
    settings: Settings,
    *,
    access_token: str,
    access_expires_at: datetime,
    refresh_token: str,
    refresh_expires_at: datetime,
) -> None:
    set_access_cookie(
        response,
        settings,
        access_token=access_token,
        access_expires_at=access_expires_at,
    )
    response.set_cookie(
        REFRESH_COOKIE,
        refresh_token,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=_secure(settings),
        samesite="strict",
        expires=refresh_expires_at,
        domain=settings.cookie_domain,
    )


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    for name, path in ((ACCESS_COOKIE, "/"), (REFRESH_COOKIE, REFRESH_COOKIE_PATH)):
        response.delete_cookie(
            name,
            path=path,
            httponly=True,
            secure=_secure(settings),
            samesite="lax",
            domain=settings.cookie_domain,
        )
