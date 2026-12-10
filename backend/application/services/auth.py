"""Authentication: login, refresh rotation with reuse detection, and logout.

Refresh tokens are opaque and stored only as SHA-256 digests. Rotation is
serialised on the token row so two concurrent refreshes cannot both succeed,
and a reused token is treated as theft unless it falls inside a short grace
window (a benign double-submit from the browser).
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import text

from backend.application.security.passwords import hash_password, verify_password
from backend.application.security.tokens import (
    create_access_token,
    digest_refresh_token,
    new_refresh_token,
)
from backend.infrastructure.config import Settings
from backend.infrastructure.database.session import set_user_context
from backend.infrastructure.errors import AppError

logger = structlog.get_logger(__name__)

_CREDENTIALS_MESSAGE = "Invalid email or password."


class AuthError(AppError):
    def __init__(self, code: str, message: str, status_code: int = 401) -> None:
        super().__init__(code=code, message=message, status_code=status_code)


@dataclass(frozen=True)
class LoginResult:
    user_id: uuid.UUID
    session_id: uuid.UUID
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime


@dataclass(frozen=True)
class RefreshResult:
    user_id: uuid.UUID
    session_id: uuid.UUID
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime


_dummy_hash_cache: dict[str, str] = {}


def _dummy_hash() -> str:
    # Equalise timing between "unknown email" and "wrong password".
    if "value" not in _dummy_hash_cache:
        _dummy_hash_cache["value"] = hash_password(uuid.uuid4().hex)
    return _dummy_hash_cache["value"]


def _session_expiry(settings: Settings, now: datetime) -> datetime:
    return now + timedelta(seconds=settings.refresh_token_ttl_seconds)


async def _issue_session(
    session: object, settings: Settings, user_id: uuid.UUID, now: datetime
) -> LoginResult:
    await set_user_context(session, user_id)  # type: ignore[arg-type]

    session_id = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "INSERT INTO auth_sessions (user_id, last_used_at) "
                "VALUES (:user_id, :now) RETURNING id"
            ),
            {"user_id": str(user_id), "now": now},
        )
    ).scalar_one()

    raw_refresh, refresh_hash = new_refresh_token()
    refresh_expires_at = _session_expiry(settings, now)
    await session.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO auth_refresh_tokens "
            "(session_id, user_id, token_hash, issued_at, expires_at) "
            "VALUES (:session_id, :user_id, :token_hash, :now, :expires_at)"
        ),
        {
            "session_id": str(session_id),
            "user_id": str(user_id),
            "token_hash": refresh_hash,
            "now": now,
            "expires_at": refresh_expires_at,
        },
    )

    access_token, access_expires_at = create_access_token(
        settings, user_id=user_id, session_id=session_id, tenant_id=None, role=None, now=now
    )

    return LoginResult(
        user_id=user_id,
        session_id=session_id,
        access_token=access_token,
        access_expires_at=access_expires_at,
        refresh_token=raw_refresh,
        refresh_expires_at=refresh_expires_at,
    )


async def login(
    session: object,
    settings: Settings,
    *,
    email: str,
    password: str,
    now: datetime | None = None,
) -> LoginResult:
    issued_at = now or datetime.now(UTC)

    row = (
        await session.execute(  # type: ignore[attr-defined]
            text("SELECT id, password_hash, is_active FROM app_login_lookup(:email)"),
            {"email": email},
        )
    ).first()

    if row is None or not row.is_active or not row.password_hash:
        verify_password(password, _dummy_hash())
        logger.info("auth.login_failed", reason="unknown_or_inactive")
        raise AuthError("INVALID_CREDENTIALS", _CREDENTIALS_MESSAGE)

    if not verify_password(password, row.password_hash):
        logger.info("auth.login_failed", reason="bad_password", user_id=str(row.id))
        raise AuthError("INVALID_CREDENTIALS", _CREDENTIALS_MESSAGE)

    result = await _issue_session(session, settings, row.id, issued_at)
    logger.info("auth.login_succeeded", user_id=str(row.id), session_id=str(result.session_id))
    return result


async def refresh(
    session: object,
    settings: Settings,
    *,
    presented_token: str,
    now: datetime | None = None,
) -> RefreshResult:
    rotated_at = now or datetime.now(UTC)
    token_hash = digest_refresh_token(presented_token)

    row = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "SELECT id, session_id, user_id, expires_at, used_at, revoked_at, "
                "session_revoked_at, tenant_id FROM app_refresh_lookup(:token_hash)"
            ),
            {"token_hash": token_hash},
        )
    ).first()

    if row is None:
        raise AuthError("INVALID_REFRESH_TOKEN", "Refresh token is not valid.")

    if row.session_revoked_at is not None:
        raise AuthError("SESSION_REVOKED", "This session has been revoked.")

    if row.expires_at <= rotated_at:
        raise AuthError("REFRESH_TOKEN_EXPIRED", "Refresh token has expired.")

    if row.revoked_at is not None:
        raise AuthError("INVALID_REFRESH_TOKEN", "Refresh token is not valid.")

    if row.used_at is not None:
        elapsed = (rotated_at - row.used_at).total_seconds()
        if elapsed <= settings.refresh_token_grace_seconds:
            # A second tab or double-click racing the first refresh. Do not
            # punish the user for a benign retry.
            raise AuthError(
                "REFRESH_IN_PROGRESS",
                "A refresh is already in progress for this session.",
                status_code=409,
            )

        # The revocation is a security action, not part of the rejected
        # request's work: commit it before raising so the error response does
        # not undo it.
        await set_user_context(session, row.user_id)  # type: ignore[arg-type]
        await _revoke_session(session, row.session_id, rotated_at, "refresh_token_reuse")
        await session.commit()  # type: ignore[attr-defined]
        logger.warning(
            "auth.refresh_reuse_detected",
            user_id=str(row.user_id),
            session_id=str(row.session_id),
        )
        raise AuthError("REFRESH_TOKEN_REUSED", "Refresh token reuse detected. Sign in again.")

    await set_user_context(session, row.user_id)  # type: ignore[arg-type]

    raw_refresh, new_hash = new_refresh_token()
    refresh_expires_at = _session_expiry(settings, rotated_at)

    new_token_id = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "INSERT INTO auth_refresh_tokens "
                "(session_id, user_id, token_hash, issued_at, expires_at) "
                "VALUES (:session_id, :user_id, :token_hash, :now, :expires_at) "
                "RETURNING id"
            ),
            {
                "session_id": str(row.session_id),
                "user_id": str(row.user_id),
                "token_hash": new_hash,
                "now": rotated_at,
                "expires_at": refresh_expires_at,
            },
        )
    ).scalar_one()

    await session.execute(  # type: ignore[attr-defined]
        text(
            "UPDATE auth_refresh_tokens SET used_at = :now, replaced_by_id = :new_id WHERE id = :id"
        ),
        {"now": rotated_at, "new_id": str(new_token_id), "id": str(row.id)},
    )
    await session.execute(  # type: ignore[attr-defined]
        text("UPDATE auth_sessions SET last_used_at = :now WHERE id = :id"),
        {"now": rotated_at, "id": str(row.session_id)},
    )

    access_token, access_expires_at = create_access_token(
        settings,
        user_id=row.user_id,
        session_id=row.session_id,
        tenant_id=row.tenant_id,
        role=None,
        now=rotated_at,
    )

    return RefreshResult(
        user_id=row.user_id,
        session_id=row.session_id,
        access_token=access_token,
        access_expires_at=access_expires_at,
        refresh_token=raw_refresh,
        refresh_expires_at=refresh_expires_at,
    )


async def _revoke_session(
    session: object, session_id: uuid.UUID, now: datetime, reason: str
) -> None:
    await session.execute(  # type: ignore[attr-defined]
        text(
            "UPDATE auth_sessions SET revoked_at = :now, revoked_reason = :reason "
            "WHERE id = :id AND revoked_at IS NULL"
        ),
        {"now": now, "reason": reason, "id": str(session_id)},
    )
    await session.execute(  # type: ignore[attr-defined]
        text(
            "UPDATE auth_refresh_tokens SET revoked_at = :now "
            "WHERE session_id = :id AND revoked_at IS NULL"
        ),
        {"now": now, "id": str(session_id)},
    )


async def logout(
    session: object, *, user_id: uuid.UUID, session_id: uuid.UUID, now: datetime | None = None
) -> None:
    revoked_at = now or datetime.now(UTC)
    await set_user_context(session, user_id)  # type: ignore[arg-type]
    await _revoke_session(session, session_id, revoked_at, "logout")
    logger.info("auth.logout", user_id=str(user_id), session_id=str(session_id))
