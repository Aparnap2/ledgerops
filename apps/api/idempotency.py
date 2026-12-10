"""Thin route helpers around the idempotency service.

Both helpers no-op when the request has no ``Idempotency-Key`` header, so an
endpoint can opt in without branching.
"""

import uuid
from collections.abc import Mapping
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services import idempotency as idem


async def claim(
    request: Request,
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    operation: str,
    payload: Any,
) -> idem.Replay | None:
    key = request.headers.get("Idempotency-Key")
    if key is None:
        return None
    return await idem.begin(
        session, tenant_id=tenant_id, operation=operation, key=key, payload=payload
    )


async def store(
    request: Request,
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    operation: str,
    status_code: int,
    body: Mapping[str, Any],
) -> None:
    key = request.headers.get("Idempotency-Key")
    if key is None:
        return
    await idem.complete(
        session,
        tenant_id=tenant_id,
        operation=operation,
        key=key,
        status_code=status_code,
        body=body,
    )
