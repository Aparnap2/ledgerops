"""Transactional outbox writer and idempotent-consumer claims (async API side).

``enqueue`` runs inside the caller's transaction: the event exists iff the
business change commits. ``claim_processed_event`` is the consumer-side
exactly-once guard: insert-or-ignore on the event id, True only for the
first delivery.
"""

import json
import uuid
from collections.abc import Mapping
from typing import Any

import structlog
from sqlalchemy import text

from backend.application.services.audit import json_safe
from backend.infrastructure.observability import inject_headers

logger = structlog.get_logger(__name__)


async def enqueue(
    session: object,
    *,
    tenant_id: uuid.UUID,
    aggregate_type: str,
    aggregate_id: uuid.UUID,
    event_type: str,
    payload: Mapping[str, Any],
) -> uuid.UUID:
    """Append an outbox event inside the caller's transaction."""
    if not event_type:
        raise ValueError("event_type must not be empty")
    bindings = structlog.contextvars.get_contextvars()
    correlation_id = bindings.get("correlation_id")
    headers = inject_headers()
    traceparent = headers.get("traceparent")

    event_id: uuid.UUID = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "INSERT INTO outbox_events "
                "(tenant_id, aggregate_type, aggregate_id, event_type, payload, "
                " correlation_id, traceparent) "
                "VALUES (:tenant_id, :aggregate_type, :aggregate_id, :event_type, "
                " CAST(:payload AS jsonb), :correlation_id, :traceparent) "
                "RETURNING id"
            ),
            {
                "tenant_id": str(tenant_id),
                "aggregate_type": aggregate_type,
                "aggregate_id": str(aggregate_id),
                "event_type": event_type,
                "payload": json.dumps(json_safe(dict(payload))),
                "correlation_id": correlation_id if isinstance(correlation_id, str) else None,
                "traceparent": traceparent,
            },
        )
    ).scalar_one()

    logger.info(
        "outbox.enqueued",
        event_id=str(event_id),
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=str(aggregate_id),
    )
    return event_id


async def claim_processed_event(
    session: object, *, tenant_id: uuid.UUID, event_id: uuid.UUID
) -> bool:
    """Record consumption of ``event_id``. True only for the first caller."""
    row = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "INSERT INTO processed_events (event_id, tenant_id) "
                "VALUES (:event_id, :tenant_id) "
                "ON CONFLICT (event_id) DO NOTHING RETURNING event_id"
            ),
            {"event_id": str(event_id), "tenant_id": str(tenant_id)},
        )
    ).first()
    return row is not None
