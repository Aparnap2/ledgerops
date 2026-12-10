"""Idempotent request replay, scoped by (tenant, operation, key).

The claim row is inserted inside the same transaction as the protected work.
That single fact gives the semantics we need without a distributed lock:

* two concurrent duplicates race on the unique index; the loser blocks until
  the winner commits or rolls back,
* if the winner commits, the loser replays its stored response,
* if the winner fails, its row disappears with its transaction and the loser
  proceeds with a fresh claim.

A completed response is only ever stored when the business work succeeded.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from backend.infrastructure.errors import AppError

MAX_KEY_LENGTH = 255
DEFAULT_TTL_SECONDS = 24 * 60 * 60


class IdempotencyError(AppError):
    pass


@dataclass(frozen=True)
class Replay:
    """A previously stored response, ready to be returned verbatim."""

    status_code: int
    body: dict[str, Any]


def request_hash(payload: Any) -> str:
    """Stable digest of a request body.

    Keys are sorted and money/ids are stringified by the caller's contract, so
    the same logical request always produces the same hash.
    """
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_key(key: str) -> str:
    key = key.strip()
    if not key:
        raise IdempotencyError(
            "IDEMPOTENCY_KEY_REQUIRED",
            "An Idempotency-Key header is required for this operation.",
            status_code=400,
        )
    if len(key) > MAX_KEY_LENGTH:
        raise IdempotencyError(
            "IDEMPOTENCY_KEY_TOO_LONG",
            f"Idempotency-Key must be at most {MAX_KEY_LENGTH} characters.",
            status_code=400,
        )
    return key


async def begin(
    session: object,
    *,
    tenant_id: uuid.UUID,
    operation: str,
    key: str,
    payload: Any,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    now: datetime | None = None,
) -> Replay | None:
    """Claim the key.

    Returns ``None`` when the caller now owns the key and must perform the
    work. Returns a :class:`Replay` when a completed response already exists.
    """
    key = _validate_key(key)
    digest = request_hash(payload)
    claimed_at = now or datetime.now(UTC)

    # A key past its TTL is reclaimable even if the purge job has not run yet.
    await session.execute(  # type: ignore[attr-defined]
        text(
            "DELETE FROM idempotency_keys "
            "WHERE tenant_id = :tenant_id AND operation = :operation AND key = :key "
            "  AND expires_at <= :now"
        ),
        {
            "tenant_id": str(tenant_id),
            "operation": operation,
            "key": key,
            "now": claimed_at,
        },
    )

    claimed = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "INSERT INTO idempotency_keys "
                "(tenant_id, operation, key, request_hash, status, expires_at) "
                "VALUES (:tenant_id, :operation, :key, :hash, 'IN_PROGRESS', :expires_at) "
                "ON CONFLICT (tenant_id, operation, key) DO NOTHING "
                "RETURNING id"
            ),
            {
                "tenant_id": str(tenant_id),
                "operation": operation,
                "key": key,
                "hash": digest,
                "expires_at": claimed_at + timedelta(seconds=ttl_seconds),
            },
        )
    ).first()

    if claimed is not None:
        return None

    existing = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "SELECT request_hash, status, response_status, response_body "
                "FROM idempotency_keys "
                "WHERE tenant_id = :tenant_id AND operation = :operation AND key = :key"
            ),
            {"tenant_id": str(tenant_id), "operation": operation, "key": key},
        )
    ).first()

    if existing is None:
        # The row vanished between the failed insert and this read; retry is
        # the caller's job, but a clear error beats a silent double-execute.
        raise IdempotencyError(
            "IDEMPOTENCY_RETRY",
            "The idempotency key changed state; retry the request.",
            status_code=409,
        )

    if existing.request_hash != digest:
        raise IdempotencyError(
            "IDEMPOTENCY_KEY_REUSED",
            "This Idempotency-Key was already used with a different request body.",
            status_code=409,
        )

    if existing.status != "COMPLETED":
        raise IdempotencyError(
            "IDEMPOTENCY_IN_PROGRESS",
            "A request with this Idempotency-Key is still in progress.",
            status_code=409,
        )

    return Replay(
        status_code=int(existing.response_status),
        body=dict(existing.response_body or {}),
    )


async def complete(
    session: object,
    *,
    tenant_id: uuid.UUID,
    operation: str,
    key: str,
    status_code: int,
    body: Mapping[str, Any],
    now: datetime | None = None,
) -> None:
    """Store the response for the claim previously taken by :func:`begin`."""
    completed_at = now or datetime.now(UTC)
    result = await session.execute(  # type: ignore[attr-defined]
        text(
            "UPDATE idempotency_keys "
            "SET status = 'COMPLETED', response_status = :status, "
            "    response_body = CAST(:body AS jsonb), completed_at = :completed_at "
            "WHERE tenant_id = :tenant_id AND operation = :operation AND key = :key "
            "  AND status = 'IN_PROGRESS'"
        ),
        {
            "tenant_id": str(tenant_id),
            "operation": operation,
            "key": key,
            "status": status_code,
            "body": json.dumps(body, default=str),
            "completed_at": completed_at,
        },
    )
    if result.rowcount != 1:
        raise IdempotencyError(
            "IDEMPOTENCY_STATE_LOST",
            "The idempotency claim was not found when completing the request.",
            status_code=409,
        )


async def purge_expired(
    session: object, *, tenant_id: uuid.UUID, now: datetime | None = None
) -> int:
    """Delete expired keys for a tenant. Called by a periodic job, not a request."""
    cutoff = now or datetime.now(UTC)
    result = await session.execute(  # type: ignore[attr-defined]
        text("DELETE FROM idempotency_keys WHERE tenant_id = :tenant_id AND expires_at < :cutoff"),
        {"tenant_id": str(tenant_id), "cutoff": cutoff},
    )
    return int(result.rowcount)
