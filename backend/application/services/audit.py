"""Write audit events inside the caller's transaction.

The writer deliberately takes the same session as the business mutation, so
the event commits or rolls back with it. Request and correlation ids come from
the structlog context bound by the request middleware, which means every call
site records them without passing them around.
"""

import json
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import text

ACTOR_TYPES = frozenset({"USER", "SYSTEM", "SERVICE"})

logger = structlog.get_logger(__name__)


def json_safe(value: Any) -> Any:
    """Convert domain values into JSON-representable ones.

    Money stays a decimal string: audit data must never be read back with
    binary floating point.
    """
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


async def record(
    session: object,
    *,
    tenant_id: uuid.UUID,
    action: str,
    resource_type: str,
    resource_id: uuid.UUID,
    actor_type: str,
    actor_id: uuid.UUID | None = None,
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
) -> uuid.UUID:
    """Append one event to the caller's transaction and return its id."""
    if actor_type not in ACTOR_TYPES:
        raise ValueError(f"unsupported actor_type: {actor_type}")
    if actor_type == "USER" and actor_id is None:
        raise ValueError("a USER audit event requires actor_id")
    if not action:
        raise ValueError("audit action must not be empty")

    bindings = structlog.contextvars.get_contextvars()
    request_id = bindings.get("request_id")
    correlation_id = bindings.get("correlation_id")

    event_id: uuid.UUID = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "INSERT INTO audit_events "
                "(tenant_id, actor_type, actor_id, action, resource_type, resource_id, "
                " before_data, after_data, request_id, correlation_id) "
                "VALUES (:tenant_id, :actor_type, :actor_id, :action, :resource_type, "
                " :resource_id, CAST(:before AS jsonb), CAST(:after AS jsonb), "
                " :request_id, :correlation_id) "
                "RETURNING id"
            ),
            {
                "tenant_id": str(tenant_id),
                "actor_type": actor_type,
                "actor_id": str(actor_id) if actor_id else None,
                "action": action,
                "resource_type": resource_type,
                "resource_id": str(resource_id),
                "before": None if before is None else json.dumps(json_safe(before)),
                "after": None if after is None else json.dumps(json_safe(after)),
                "request_id": request_id if isinstance(request_id, str) else None,
                "correlation_id": correlation_id if isinstance(correlation_id, str) else None,
            },
        )
    ).scalar_one()

    logger.info(
        "audit.recorded",
        audit_event_id=str(event_id),
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
    )
    return event_id
