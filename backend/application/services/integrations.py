"""Integration notification handling and shared email ingestion.

Webhook side (async, API process): resolve connection → persist receipts →
enqueue outbox events in the same transaction. The notification is acked
only after that commit.

Worker side: fetch message + attachments through the provider adapter and
converge on :func:`ingest_attachments`, which feeds the same
``upload_document`` pipeline as web uploads. Sender→client resolution uses
the connection's tenant exclusively and never guesses: zero or multiple
matches leave the receipt FAILED with CLIENT_UNRESOLVED.
"""

import hashlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

import structlog
from sqlalchemy import text

from backend.application.services import documents as document_service
from backend.application.services import outbox
from backend.application.services.scanning import MalwareScanner
from backend.domain.integrations.events import Attachment
from backend.infrastructure.database.session import set_tenant_context
from backend.infrastructure.errors import AppError
from backend.infrastructure.storage.base import StorageBackend

logger = structlog.get_logger(__name__)


async def resolve_connection(session: object, connection_id: uuid.UUID) -> dict[str, Any]:
    """Resolve a trusted connection via the SECURITY DEFINER lookup."""
    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    "SELECT id, tenant_id, status, webhook_secret_hash, history_cursor, "
                    "watch_expires_at FROM app_resolve_connection(:connection_id)"
                ),
                {"connection_id": str(connection_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError("WEBHOOK_UNAUTHORIZED", "Unknown integration connection.", status_code=401)
    return dict(row)


async def handle_notifications(
    session: object,
    *,
    connection_id: uuid.UUID,
    tenant_id: uuid.UUID,
    provider_event_id: str,
    provider_message_ids: list[str],
) -> dict[str, int]:
    """Persist receipts + outbox events for one notification. Returns counts.

    Dedupe happens at two levels: the same notification event id inserts
    nothing (duplicate ack), and each message gets at most one receipt per
    connection (the consumer additionally short-circuits COMPLETED ones).
    """
    await set_tenant_context(session, tenant_id)  # type: ignore[arg-type]
    received = 0
    duplicates = 0
    for message_id in provider_message_ids:
        # One notification can carry several messages; the receipt identity
        # is (event, message) so batches dedupe per message, not per batch.
        effective_event_id = f"{provider_event_id}#{message_id}"
        receipt_id = (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    "INSERT INTO integration_events "
                    "(tenant_id, connection_id, provider_event_id, provider_message_id) "
                    "VALUES (:t, :c, :eid, :mid) "
                    "ON CONFLICT (connection_id, provider_event_id) DO NOTHING RETURNING id"
                ),
                {
                    "t": str(tenant_id),
                    "c": str(connection_id),
                    "eid": effective_event_id,
                    "mid": message_id,
                },
            )
        ).first()
        if receipt_id is None:
            duplicates += 1
            continue
        await outbox.enqueue(
            session,
            tenant_id=tenant_id,
            aggregate_type="integration_connection",
            aggregate_id=connection_id,
            event_type="integration.message_received",
            payload={
                "receipt_id": str(receipt_id[0]),
                "connection_id": str(connection_id),
                "provider_message_id": message_id,
                "provider_event_id": provider_event_id,
            },
        )
        received += 1
    logger.info(
        "integration.notification_received",
        connection_id=str(connection_id),
        provider_event_id=provider_event_id,
        received=received,
        duplicates=duplicates,
    )
    return {"received": received, "duplicates": duplicates}


async def _single(data: bytes) -> AsyncIterator[bytes]:
    yield data


async def ingest_attachments(
    session: object,
    *,
    storage: StorageBackend,
    scanner: MalwareScanner,
    tenant_id: uuid.UUID,
    client_id: uuid.UUID,
    sender_email: str,
    attachments: list[Attachment],
    source_channel: str,
    max_bytes: int,
) -> list[dict[str, Any]]:
    """Feed fetched attachments into the shared document pipeline."""
    await set_tenant_context(session, tenant_id)  # type: ignore[arg-type]
    documents: list[dict[str, Any]] = []
    for attachment in attachments:
        outcome = await document_service.upload_document(
            session,
            storage=storage,
            scanner=scanner,
            tenant_id=tenant_id,
            actor_id=None,
            client_id=client_id,
            period_id=None,
            document_type=None,
            filename=attachment.filename,
            stream=_single(attachment.data),
            idempotency_key=None,
            max_bytes=max_bytes,
            source_channel=source_channel,
            received_from=sender_email,
        )
        if outcome.record is not None:
            documents.append(outcome.record)
    logger.info(
        "integration.ingested",
        tenant_id=str(tenant_id),
        client_id=str(client_id),
        documents=len(documents),
        sha256s=[hashlib.sha256(a.data).hexdigest()[:12] for a in attachments],
    )
    return documents
