"""IMAP fallback poll task (manual trigger only — never beat-scheduled).

Polling is a fallback for providers without push support. The normal
intake trigger is the notification webhook + reconciliation; this task
exists so a configured IMAP mailbox converges on the same ingestion
pipeline when an operator runs it explicitly.
"""

from typing import Any

import structlog
from sqlalchemy import create_engine, text

from apps.worker.celery_app import app
from apps.worker.integration_tasks import run_ingest
from backend.infrastructure.config import get_settings
from backend.infrastructure.email.parser import parse_raw_email
from backend.infrastructure.email.poller import fetch_unseen, imap_enabled

logger = structlog.get_logger(__name__)


def _resolve_unique_client(sender: str) -> tuple[Any, Any] | None:
    engine = create_engine(get_settings().database_url_sync)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT tenant_id, id FROM clients "
                    "WHERE lower(email) = lower(:sender) AND status = 'ACTIVE'"
                ),
                {"sender": sender},
            ).all()
    finally:
        engine.dispose()
    if len(rows) != 1:
        return None
    return rows[0][0], rows[0][1]


@app.task(name="ledgerops.email.poll")
def poll_email() -> dict[str, Any]:
    settings = get_settings()
    if not imap_enabled(settings):
        return {"enabled": False, "messages": 0, "processed": 0, "failed": 0}

    parsed_messages = [
        parse_raw_email(raw) for raw in fetch_unseen(settings, settings.email_poll_limit)
    ]
    processed = 0
    failed = 0
    for parsed in parsed_messages:
        resolved = _resolve_unique_client(parsed.sender_email)
        if resolved is None:
            failed += 1
            logger.warning("email.poll_client_unresolved", sender=parsed.sender_email)
            continue
        tenant_id, client_id = resolved
        try:
            run_ingest(settings, tenant_id, client_id, parsed.sender_email, parsed.attachments)
            processed += 1
        except Exception:
            failed += 1
            logger.exception(
                "email.poll_message_failed",
                provider_message_id=parsed.provider_message_id,
            )
    return {
        "enabled": True,
        "messages": len(parsed_messages),
        "processed": processed,
        "failed": failed,
    }
