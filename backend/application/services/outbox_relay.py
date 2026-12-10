"""Outbox relay engine (synchronous; runs in the worker process).

``relay_once`` claims a batch with ``FOR UPDATE SKIP LOCKED`` (concurrent
relays never double-claim), publishes each event through the supplied
callback, then marks it DONE. Publisher failures return the row to PENDING
with exponential availability backoff; after ``max_attempts`` the row is
FAILED terminally. Unknown-zero-route events fail terminally on first relay.

The relay connects as the migration owner (cross-tenant publisher) — the
API process never receives these credentials.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

logger = structlog.get_logger(__name__)

MAX_ATTEMPTS = 5
_BASE_BACKOFF_SECONDS = 5


@dataclass(frozen=True)
class RelayEvent:
    id: uuid.UUID
    tenant_id: uuid.UUID
    aggregate_type: str
    aggregate_id: uuid.UUID
    event_type: str
    payload: dict[str, Any]
    correlation_id: str | None
    traceparent: str | None
    attempts: int


Publisher = Callable[[RelayEvent], None]


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=_BASE_BACKOFF_SECONDS * (2 ** min(attempts, 6)))


def relay_once(
    database_url: str,
    publish: Publisher,
    *,
    batch_size: int = 50,
    worker_id: str = "relay-1",
    known_event_types: Any = None,
    max_attempts: int = MAX_ATTEMPTS,
    now: datetime | None = None,
    engine: Engine | None = None,
) -> dict[str, int]:
    """Claim and publish one batch. Returns counts by outcome."""
    claimed_at = now or datetime.now(UTC)
    owned = engine is None
    active_engine = engine or create_engine(database_url)
    counts = {"claimed": 0, "done": 0, "retry": 0, "failed": 0}
    try:
        with active_engine.begin() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, tenant_id, aggregate_type, aggregate_id, event_type, "
                        "payload, correlation_id, traceparent, attempts "
                        "FROM outbox_events "
                        "WHERE status = 'PENDING' AND available_at <= :now "
                        "ORDER BY created_at "
                        "LIMIT :batch "
                        "FOR UPDATE SKIP LOCKED"
                    ),
                    {"now": claimed_at, "batch": batch_size},
                )
                .mappings()
                .all()
            )
            events: list[RelayEvent] = []
            for row in rows:
                conn.execute(
                    text(
                        "UPDATE outbox_events SET status = 'PROCESSING', "
                        "locked_at = :now, locked_by = :worker, attempts = attempts + 1 "
                        "WHERE id = :id"
                    ),
                    {"now": claimed_at, "worker": worker_id, "id": str(row["id"])},
                )
                events.append(
                    RelayEvent(
                        id=row["id"],
                        tenant_id=row["tenant_id"],
                        aggregate_type=row["aggregate_type"],
                        aggregate_id=row["aggregate_id"],
                        event_type=row["event_type"],
                        payload=dict(row["payload"] or {}),
                        correlation_id=row["correlation_id"],
                        traceparent=row["traceparent"],
                        attempts=int(row["attempts"]) + 1,
                    )
                )
        counts["claimed"] = len(events)

        for event in events:
            if known_event_types is not None and event.event_type not in known_event_types:
                _mark(
                    active_engine,
                    event.id,
                    status="FAILED",
                    last_error=f"no route registered for event_type={event.event_type}",
                )
                counts["failed"] += 1
                logger.error(
                    "outbox.relay_unrouted",
                    event_id=str(event.id),
                    event_type=event.event_type,
                    correlation_id=event.correlation_id,
                )
                continue
            try:
                publish(event)
            except Exception as exc:
                if event.attempts >= max_attempts:
                    _mark(
                        active_engine,
                        event.id,
                        status="FAILED",
                        last_error=f"{type(exc).__name__}: {exc}"[:500],
                    )
                    counts["failed"] += 1
                else:
                    _mark(
                        active_engine,
                        event.id,
                        status="PENDING",
                        last_error=f"{type(exc).__name__}: {exc}"[:500],
                        available_at=claimed_at + _backoff(event.attempts),
                    )
                    counts["retry"] += 1
                logger.warning(
                    "outbox.relay_publish_failed",
                    event_id=str(event.id),
                    event_type=event.event_type,
                    correlation_id=event.correlation_id,
                    attempts=event.attempts,
                    exception_type=type(exc).__name__,
                )
                continue
            _mark(active_engine, event.id, status="DONE", processed_at=claimed_at)
            counts["done"] += 1
            logger.info(
                "outbox.relay_delivered",
                event_id=str(event.id),
                event_type=event.event_type,
                correlation_id=event.correlation_id,
            )
    finally:
        if owned:
            active_engine.dispose()
    return counts


def _mark(
    engine: Engine,
    event_id: uuid.UUID,
    *,
    status: str,
    last_error: str | None = None,
    available_at: datetime | None = None,
    processed_at: datetime | None = None,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE outbox_events SET status = :status, last_error = :last_error, "
                "available_at = coalesce(:available_at, available_at), "
                "processed_at = :processed_at, locked_at = NULL, locked_by = NULL "
                "WHERE id = :id"
            ),
            {
                "status": status,
                "last_error": last_error,
                "available_at": available_at,
                "processed_at": processed_at,
                "id": str(event_id),
            },
        )


def headers_for(event: RelayEvent) -> dict[str, str]:
    """Celery headers carrying the event's trace context + correlation."""
    headers: dict[str, str] = {}
    if event.traceparent:
        headers["traceparent"] = event.traceparent
    if event.correlation_id:
        headers["x-correlation-id"] = event.correlation_id
    headers["x-tenant-id"] = str(event.tenant_id)
    return headers


def payload_for(event: RelayEvent) -> Mapping[str, Any]:
    return {
        "event_id": str(event.id),
        "tenant_id": str(event.tenant_id),
        "aggregate_type": event.aggregate_type,
        "aggregate_id": str(event.aggregate_id),
        "event_type": event.event_type,
        "correlation_id": event.correlation_id,
        "payload": event.payload,
    }
