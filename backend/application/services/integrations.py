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


class StaleAttachmentClaim(Exception):
    """The attachment row is now owned by a newer claim generation."""


_ATTACHMENT_WAIT_SECONDS = 30.0
_ATTACHMENT_POLL_SECONDS = 0.25


async def _claim_attachment(
    session: object,
    *,
    tenant_id: uuid.UUID,
    scope: dict[str, Any],
    attachment_id: str,
) -> tuple[str, dict[str, Any] | None]:
    """Atomically claim one attachment ingestion for this execution.

    Returns ("owned", None) or ("completed", record). A PROCESSING row from
    an older generation (previous owner fenced out at the message claim) is
    taken over; completion links the resulting document_id transactionally.
    """
    import asyncio as _asyncio
    import time as _time

    connection_id = str(scope["connection_id"])
    message_id = str(scope["provider_message_id"])
    token = str(scope["claim_token"])
    generation = int(scope["claim_generation"])
    deadline = _time.monotonic() + _ATTACHMENT_WAIT_SECONDS

    # Commits below end the transaction-local RLS context; re-set it after each.
    await set_tenant_context(session, tenant_id)  # type: ignore[arg-type]
    while True:
        inserted = (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    "INSERT INTO integration_attachment_ingestions "
                    "(tenant_id, connection_id, provider_message_id, provider_attachment_id, "
                    " claim_token, claim_generation) "
                    "VALUES (:t, :c, :m, :a, :token, :gen) "
                    "ON CONFLICT (connection_id, provider_message_id, provider_attachment_id) "
                    "DO NOTHING RETURNING provider_attachment_id"
                ),
                {
                    "t": str(tenant_id),
                    "c": connection_id,
                    "m": message_id,
                    "a": attachment_id,
                    "token": token,
                    "gen": generation,
                },
            )
        ).first()
        if inserted is not None:
            await session.commit()  # type: ignore[attr-defined]
            await set_tenant_context(session, tenant_id)  # type: ignore[arg-type]
            return ("owned", None)

        row = (
            (
                await session.execute(  # type: ignore[attr-defined]
                    text(
                        "SELECT status, document_id, claim_token, claim_generation "
                        "FROM integration_attachment_ingestions "
                        "WHERE connection_id = :c AND provider_message_id = :m "
                        "AND provider_attachment_id = :a"
                    ),
                    {"c": connection_id, "m": message_id, "a": attachment_id},
                )
            )
            .mappings()
            .one()
        )

        if row["status"] == "COMPLETED" and row["document_id"] is not None:
            record = await document_service.get_document_row(
                session, tenant_id=tenant_id, document_id=row["document_id"]
            )
            return ("completed", record)

        if row["claim_generation"] < generation or (
            row["claim_generation"] == generation and row["claim_token"] == token
        ):
            took = (
                await session.execute(  # type: ignore[attr-defined]
                    text(
                        "UPDATE integration_attachment_ingestions "
                        "SET claim_token = :token, claim_generation = :gen, "
                        "status = 'PROCESSING', updated_at = now() "
                        "WHERE connection_id = :c AND provider_message_id = :m "
                        "AND provider_attachment_id = :a AND claim_generation = :observed "
                        "RETURNING provider_attachment_id"
                    ),
                    {
                        "token": token,
                        "gen": generation,
                        "c": connection_id,
                        "m": message_id,
                        "a": attachment_id,
                        "observed": int(row["claim_generation"]),
                    },
                )
            ).first()
            if took is not None:
                await session.commit()  # type: ignore[attr-defined]
                await set_tenant_context(session, tenant_id)  # type: ignore[arg-type]
                return ("owned", None)
        elif int(row["claim_generation"]) > generation:
            raise StaleAttachmentClaim(
                f"attachment {attachment_id} owned by newer generation {row['claim_generation']}"
            )

        if _time.monotonic() >= deadline:
            raise StaleAttachmentClaim(f"attachment {attachment_id} claim busy")
        await _asyncio.sleep(_ATTACHMENT_POLL_SECONDS)


async def _link_attachment(
    session: object,
    *,
    tenant_id: uuid.UUID,
    scope: dict[str, Any],
    attachment_id: str,
    document_id: Any,
) -> None:
    # upload_document committed internally, dropping transaction-local RLS context.
    await set_tenant_context(session, tenant_id)  # type: ignore[arg-type]
    updated = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "UPDATE integration_attachment_ingestions "
                "SET status = 'COMPLETED', document_id = :doc, updated_at = now() "
                "WHERE connection_id = :c AND provider_message_id = :m "
                "AND provider_attachment_id = :a "
                "AND claim_token = :token AND claim_generation = :gen "
                "RETURNING provider_attachment_id"
            ),
            {
                "doc": str(document_id),
                "c": str(scope["connection_id"]),
                "m": str(scope["provider_message_id"]),
                "a": attachment_id,
                "token": str(scope["claim_token"]),
                "gen": int(scope["claim_generation"]),
            },
        )
    ).first()
    if updated is None:
        raise StaleAttachmentClaim(f"attachment {attachment_id} claim fenced out at link time")
    await session.commit()  # type: ignore[attr-defined]
    await set_tenant_context(session, tenant_id)  # type: ignore[arg-type]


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
    attachment_scope: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Feed fetched attachments into the shared document pipeline.

    With an ``attachment_scope`` (provider path), each attachment is claimed
    in ``integration_attachment_ingestions`` keyed by stable provider
    attachment identity before upload, and linked to its document after —
    retries and takeovers therefore cannot create a second document for
    the same attachment. Without a scope (IMAP fallback), uploads rely on
    content deduplication only.
    """
    documents: list[dict[str, Any]] = []
    for attachment in attachments:
        # upload_document commits internally, dropping transaction-local RLS
        # context — reset it every iteration (unscoped path included).
        await set_tenant_context(session, tenant_id)  # type: ignore[arg-type]
        scoped_attachment_id = attachment.attachment_id
        if attachment_scope is not None and not scoped_attachment_id:
            # Fail closed: derive a stable identity from content rather than
            # silently bypassing the attachment claim.
            scoped_attachment_id = "sha256:" + hashlib.sha256(attachment.data).hexdigest()
        record: dict[str, Any] | None = None
        if attachment_scope is not None and scoped_attachment_id:
            kind, existing_record = await _claim_attachment(
                session,
                tenant_id=tenant_id,
                scope=attachment_scope,
                attachment_id=scoped_attachment_id,
            )
            if kind == "completed":
                if existing_record is None:
                    raise StaleAttachmentClaim("completed attachment missing document")
                documents.append(existing_record)
                continue
        idempotency_key = None
        if attachment_scope is not None and scoped_attachment_id:
            # Backstop for the takeover-overlap window: even if a stale
            # predecessor and successor both reach upload_document, the
            # idempotency claim serialises them into exactly one document.
            idempotency_key = (
                f"integration-attachment:{attachment_scope['connection_id']}:"
                f"{attachment_scope['provider_message_id']}:{scoped_attachment_id}"
            )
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
            idempotency_key=idempotency_key,
            max_bytes=max_bytes,
            source_channel=source_channel,
            received_from=sender_email,
        )
        if outcome.replay is not None:
            record = dict(outcome.replay.body)
        elif outcome.record is not None:
            record = outcome.record
        if record is not None:
            if attachment_scope is not None and scoped_attachment_id:
                await _link_attachment(
                    session,
                    tenant_id=tenant_id,
                    scope=attachment_scope,
                    attachment_id=scoped_attachment_id,
                    document_id=record["id"],
                )
            documents.append(record)
    logger.info(
        "integration.ingested",
        tenant_id=str(tenant_id),
        client_id=str(client_id),
        documents=len(documents),
        sha256s=[hashlib.sha256(a.data).hexdigest()[:12] for a in attachments],
    )
    return documents
