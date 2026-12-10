"""Access-token signing and opaque refresh-token generation."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from backend.infrastructure.config import Settings

JWT_TYPE_ACCESS = "access"
REFRESH_TOKEN_BYTES = 32


class TokenError(Exception):
    """Raised when a token is missing, malformed, expired or misdirected."""


def digest_refresh_token(raw_token: str) -> str:
    """Hash an opaque refresh token for storage and lookup."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def new_refresh_token() -> tuple[str, str]:
    """Return ``(raw_token, token_hash)``. The raw value is never stored."""
    raw = secrets.token_urlsafe(REFRESH_TOKEN_BYTES)
    return raw, digest_refresh_token(raw)


def create_access_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    tenant_id: uuid.UUID | None,
    role: str | None,
    now: datetime | None = None,
) -> tuple[str, datetime]:
    issued_at = now or datetime.now(UTC)
    expires_at = issued_at + timedelta(seconds=settings.access_token_ttl_seconds)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "sid": str(session_id),
        "typ": JWT_TYPE_ACCESS,
        "tid": str(tenant_id) if tenant_id else None,
        "role": role,
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
        "jti": str(uuid.uuid4()),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    encoded = jwt.encode(
        payload,
        settings.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    return encoded, expires_at


def decode_access_token(settings: Settings, token: str) -> dict[str, Any]:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "typ"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc

    if claims.get("typ") != JWT_TYPE_ACCESS:
        raise TokenError("wrong token type")
    return claims
