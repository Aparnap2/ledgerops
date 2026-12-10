"""Dead-letter writer used by the Celery failure handler.

Synchronous by design: Celery signals run outside the async API process.
Writes use the least-privilege application role with the task's tenant
context set transaction-locally (RLS still applies). A failed DLQ write is
logged and swallowed — it must never mask the original task failure or
break acknowledgement handling.
"""

from __future__ import annotations

import json
from typing import Any

import structlog
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.application.services.audit import json_safe
from backend.infrastructure.config import get_settings
from backend.infrastructure.logging import redact_value

logger = structlog.get_logger(__name__)

_url_override: str | None = None
_MAX_PAYLOAD_CHARS = 4000
_MAX_MESSAGE_CHARS = 500


def configure_dlq(database_url: str | None) -> None:
    """Override the DLQ database URL (tests point this at the test DB)."""
    global _url_override
    _url_override = database_url


def resolve_sync_app_url() -> str:
    """Synchronous psycopg URL for the application role (worker-side)."""
    settings = get_settings()
    return (
        make_url(settings.database_url)
        .set(drivername="postgresql+psycopg")
        .render_as_string(hide_password=False)
    )


def _resolve_url() -> str:
    if _url_override:
        return _url_override
    return resolve_sync_app_url()


def _sanitized_payload(args: Any, kwargs: Any) -> str:
    redacted = redact_value(json_safe({"args": args, "kwargs": kwargs}))
    text = json.dumps(redacted, default=str)
    if len(text) > _MAX_PAYLOAD_CHARS:
        return text[:_MAX_PAYLOAD_CHARS] + "…[truncated]"
    return text


def record_dead_letter(
    *,
    tenant_id: str | None,
    task_name: str,
    celery_task_id: str,
    correlation_id: str | None,
    trace_id: str | None,
    args: Any,
    kwargs: Any,
    exception: BaseException | None,
    attempts: int,
) -> bool:
    """Insert one DLQ row. Returns False (and logs) when the write fails."""
    try:
        engine = create_engine(_resolve_url())
        try:
            with engine.begin() as conn:
                if tenant_id:
                    conn.execute(
                        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
                        {"tenant_id": tenant_id},
                    )
                conn.execute(
                    text(
                        "INSERT INTO dead_letter_tasks "
                        "(tenant_id, task_name, celery_task_id, correlation_id, trace_id, "
                        " payload, exception_type, exception_message, attempts) "
                        "VALUES (:tenant_id, :task_name, :celery_task_id, :correlation_id, "
                        " :trace_id, :payload, :exception_type, :exception_message, :attempts)"
                    ),
                    {
                        "tenant_id": tenant_id,
                        "task_name": task_name,
                        "celery_task_id": celery_task_id,
                        "correlation_id": correlation_id,
                        "trace_id": trace_id,
                        "payload": _sanitized_payload(args, kwargs),
                        "exception_type": type(exception).__name__ if exception else None,
                        "exception_message": (
                            str(exception)[:_MAX_MESSAGE_CHARS] if exception else None
                        ),
                        "attempts": attempts,
                    },
                )
        finally:
            engine.dispose()
    except Exception:
        logger.exception(
            "dlq.write_failed",
            task_name=task_name,
            celery_task_id=celery_task_id,
            correlation_id=correlation_id,
        )
        return False
    logger.warning(
        "dlq.task_dead_lettered",
        task_name=task_name,
        celery_task_id=celery_task_id,
        correlation_id=correlation_id,
        attempts=attempts,
    )
    return True
