"""Integration worker tasks: process notifications, reconcile, renew watches.

``process_message`` is the outbox consumer for ``integration.message_received``:
claim the receipt → fetch via adapter → resolve sender→client in the
connection's tenant (never guessed) → ingest attachments through the shared
pipeline → complete the receipt. Provider errors propagate so Celery
retries with backoff and eventually dead-letters.
"""

import asyncio
import json
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from apps.worker.celery_app import app
from apps.worker.outbox_tasks import register_route
from backend.application.services import integrations as integration_service
from backend.application.services.scanning import NoOpMalwareScanner
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.integrations.gmail.client import gmail_adapter
from backend.infrastructure.storage import create_storage

logger = structlog.get_logger(__name__)


def _adapter_for(provider: str, settings: Settings) -> Any:
    if provider == "GMAIL":
        return gmail_adapter(settings.gmail_api_base_url)
    raise RuntimeError(f"no adapter implemented for provider {provider} (post-Gate B)")


def _owner_engine() -> Engine:
    return create_engine(get_settings().database_url_sync)


async def _ingest(
    settings: Settings,
    tenant_id: Any,
    client_id: Any,
    sender: str,
    attachments: Any,
    attachment_scope: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Ingest with a locally-scoped engine (disposed with the call).

    The shared process engine is bound to whichever loop configured it
    first; a per-call engine keeps worker ingestion correct regardless of
    the calling loop (and is cheap at email-ingestion rates).
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            return await integration_service.ingest_attachments(
                session,
                storage=create_storage(settings),
                scanner=NoOpMalwareScanner(),
                tenant_id=tenant_id,
                client_id=client_id,
                sender_email=sender,
                attachments=attachments,
                source_channel="EMAIL",
                max_bytes=settings.max_document_bytes,
                attachment_scope=attachment_scope,
            )
    finally:
        await engine.dispose()


class _WorkerLoop:
    """Dedicated event-loop thread for async ingestion from sync workers."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="ledgerops-worker-loop", daemon=True
        )
        self._thread.start()

    def run(self, coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()


_worker_loop: _WorkerLoop | None = None


def run_ingest(
    settings: Settings,
    tenant_id: Any,
    client_id: Any,
    sender: str,
    attachments: Any,
    attachment_scope: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run async ingestion on the persistent worker-loop thread."""
    global _worker_loop
    if _worker_loop is None:
        _worker_loop = _WorkerLoop()
    result: list[dict[str, Any]] = _worker_loop.run(
        _ingest(settings, tenant_id, client_id, sender, attachments, attachment_scope)
    )
    return result


def _resolve_client(engine: Engine, tenant_id: Any, sender: str | None) -> Any | None:
    """Exactly-one client by email in this tenant, else None (never guessed)."""
    if not sender:
        return None
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id FROM clients WHERE tenant_id = :t "
                "AND lower(email) = lower(:sender) AND status = 'ACTIVE'"
            ),
            {"t": str(tenant_id), "sender": sender},
        ).all()
    return rows[0][0] if len(rows) == 1 else None


def _mark_receipt(
    engine: Engine,
    receipt_id: Any,
    *,
    status: str,
    document_ids: list[str] | None = None,
    last_error: str | None = None,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE integration_events SET status = :status, "
                "document_ids = CAST(:ids AS jsonb), last_error = :error, "
                "attempts = attempts + 1, updated_at = now() WHERE id = :id"
            ),
            {
                "status": status,
                "ids": json.dumps(document_ids or []),
                "error": last_error,
                "id": str(receipt_id),
            },
        )


CLAIM_TTL_SECONDS = 60
CLAIM_WAIT_SECONDS = 30.0
_CLAIM_POLL_SECONDS = 0.25


class MessageClaimBusy(RuntimeError):
    """Another worker holds this message's claim and it has not expired."""


class StaleClaimError(RuntimeError):
    """This execution no longer owns the claim (fenced out by a takeover)."""


@dataclass(frozen=True)
class ClaimHandle:
    token: str
    generation: int


def _acquire_claim(
    engine: Engine,
    *,
    tenant_id: Any,
    connection_id: Any,
    provider_message_id: str,
    receipt_id: Any,
) -> tuple[str, ClaimHandle | None, list[Any], str | None]:
    """Atomically acquire the (connection, message) claim for this execution.

    A fresh random token per execution plus a monotonic generation fence
    ownership: matching receipt_id alone never grants ownership, so two
    simultaneous executions of the same receipt cannot both proceed.
    Takeover after heartbeat expiry CAS-increments the generation.
    Returns ("owned", handle, [], None) | ("completed", None, doc_ids, None)
    | ("failed", None, [], error).
    """
    import time as _time
    import uuid as _uuid

    token = _uuid.uuid4().hex
    deadline = _time.monotonic() + CLAIM_WAIT_SECONDS
    while True:
        with engine.begin() as conn:
            inserted = conn.execute(
                text(
                    "INSERT INTO integration_message_claims "
                    "(tenant_id, connection_id, provider_message_id, receipt_id, status, "
                    " claim_token, claim_generation) "
                    "VALUES (:t, :c, :m, :r, 'PROCESSING', :token, 1) "
                    "ON CONFLICT (connection_id, provider_message_id) DO NOTHING "
                    "RETURNING claim_generation"
                ),
                {
                    "t": str(tenant_id),
                    "c": str(connection_id),
                    "m": provider_message_id,
                    "r": str(receipt_id),
                    "token": token,
                },
            ).first()
            if inserted is not None:
                return ("owned", ClaimHandle(token=token, generation=1), [], None)
            row = (
                conn.execute(
                    text(
                        "SELECT receipt_id, status, document_ids, last_error, claimed_at, "
                        "claim_token, claim_generation FROM integration_message_claims "
                        "WHERE connection_id = :c AND provider_message_id = :m"
                    ),
                    {"c": str(connection_id), "m": provider_message_id},
                )
                .mappings()
                .one()
            )
            if row["status"] == "COMPLETED":
                return ("completed", None, list(row["document_ids"] or []), None)
            if row["status"] == "FAILED":
                return ("failed", None, [], str(row["last_error"] or "processing failed"))
            cutoff = datetime.now(UTC) - timedelta(seconds=CLAIM_TTL_SECONDS)
            if row["claimed_at"] < cutoff:
                took = conn.execute(
                    text(
                        "UPDATE integration_message_claims SET claim_token = :token, "
                        "claim_generation = claim_generation + 1, receipt_id = :r, "
                        "claimed_at = now() "
                        "WHERE connection_id = :c AND provider_message_id = :m "
                        "AND claim_generation = :gen AND claimed_at < :cutoff "
                        "RETURNING claim_generation"
                    ),
                    {
                        "token": token,
                        "r": str(receipt_id),
                        "c": str(connection_id),
                        "m": provider_message_id,
                        "gen": row["claim_generation"],
                        "cutoff": cutoff,
                    },
                ).first()
                if took is not None:
                    logger.warning(
                        "integration.claim_taken_over",
                        connection_id=str(connection_id),
                        provider_message_id=provider_message_id,
                        generation=int(took[0]),
                    )
                    return ("owned", ClaimHandle(token=token, generation=int(took[0])), [], None)
        if _time.monotonic() >= deadline:
            raise MessageClaimBusy(f"message {provider_message_id} claim held by another worker")
        _time.sleep(_CLAIM_POLL_SECONDS)


def _heartbeat_claim(
    engine: Engine, *, connection_id: Any, provider_message_id: str, handle: ClaimHandle
) -> None:
    """Refresh the lease; raise StaleClaimError when fenced out."""
    with engine.begin() as conn:
        updated = conn.execute(
            text(
                "UPDATE integration_message_claims SET claimed_at = now() "
                "WHERE connection_id = :c AND provider_message_id = :m "
                "AND claim_token = :token AND claim_generation = :gen "
                "RETURNING connection_id"
            ),
            {
                "c": str(connection_id),
                "m": provider_message_id,
                "token": handle.token,
                "gen": handle.generation,
            },
        ).first()
    if updated is None:
        raise StaleClaimError(f"claim fenced out for message {provider_message_id}")


def _release_claim(
    engine: Engine, *, connection_id: Any, provider_message_id: str, handle: ClaimHandle
) -> None:
    """Backdate the heartbeat so the next attempt can take over promptly."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE integration_message_claims "
                "SET claimed_at = now() - make_interval(secs => :ttl) "
                "WHERE connection_id = :c AND provider_message_id = :m "
                "AND claim_token = :token AND claim_generation = :gen"
            ),
            {
                "ttl": CLAIM_TTL_SECONDS + 1,
                "c": str(connection_id),
                "m": provider_message_id,
                "token": handle.token,
                "gen": handle.generation,
            },
        )


def _finish_claim(
    engine: Engine,
    *,
    connection_id: Any,
    provider_message_id: str,
    handle: ClaimHandle,
    status: str,
    document_ids: list[str] | None = None,
    last_error: str | None = None,
) -> bool:
    """Fenced completion: only the current token+generation may finish.

    Also converges every pending receipt for this message to the same
    terminal state, so duplicate deliveries end consistently.
    Returns False when this execution has been fenced out.
    """
    with engine.begin() as conn:
        updated = conn.execute(
            text(
                "UPDATE integration_message_claims SET status = :status, "
                "document_ids = CAST(:ids AS jsonb), last_error = :error, "
                "completed_at = now() "
                "WHERE connection_id = :c AND provider_message_id = :m "
                "AND claim_token = :token AND claim_generation = :gen "
                "RETURNING connection_id"
            ),
            {
                "status": status,
                "ids": json.dumps(document_ids or []),
                "error": last_error,
                "c": str(connection_id),
                "m": provider_message_id,
                "token": handle.token,
                "gen": handle.generation,
            },
        ).first()
        if updated is None:
            return False
        conn.execute(
            text(
                "UPDATE integration_events SET status = :status, "
                "document_ids = CAST(:ids AS jsonb), last_error = :error, "
                "attempts = attempts + 1, updated_at = now() "
                "WHERE connection_id = :c AND provider_message_id = :m "
                "AND status IN ('RECEIVED', 'PROCESSING')"
            ),
            {
                "status": status,
                "ids": json.dumps(document_ids or []),
                "error": last_error,
                "c": str(connection_id),
                "m": provider_message_id,
            },
        )
    return True


def _process_one(engine: Engine, settings: Settings, event: dict[str, Any]) -> dict[str, Any]:
    raw_nested = event.get("payload")
    nested: dict[str, Any] = raw_nested if isinstance(raw_nested, dict) else {}
    receipt_id = event.get("receipt_id") or nested.get("receipt_id")
    connection_id = event.get("connection_id") or nested.get("connection_id")
    provider_message_id = str(event.get("provider_message_id") or nested.get("provider_message_id"))

    with engine.connect() as conn:
        receipt = (
            conn.execute(
                text(
                    "SELECT status, tenant_id, document_ids FROM integration_events WHERE id = :id"
                ),
                {"id": str(receipt_id)},
            )
            .mappings()
            .first()
        )
        if receipt is None:
            return {"missing": True}
        if receipt["status"] == "COMPLETED":
            return {"duplicate": True}
        connection = (
            conn.execute(
                text(
                    "SELECT tenant_id, provider, external_mailbox_id, history_cursor, status "
                    "FROM integration_connections WHERE id = :id"
                ),
                {"id": str(connection_id)},
            )
            .mappings()
            .one()
        )
    tenant_id = connection["tenant_id"]
    adapter = _adapter_for(str(connection["provider"]), settings)

    # Exclusive, fenced ownership of this (connection, message) — a matching
    # receipt_id alone never grants ownership to a second execution.
    claim_kind, handle, claim_document_ids, claim_error = _acquire_claim(
        engine,
        tenant_id=tenant_id,
        connection_id=connection_id,
        provider_message_id=provider_message_id,
        receipt_id=receipt_id,
    )
    if claim_kind == "completed":
        _mark_receipt(
            engine,
            receipt_id,
            status="COMPLETED",
            document_ids=[str(d) for d in claim_document_ids],
        )
        return {"duplicate": True}
    if claim_kind == "failed":
        _mark_receipt(engine, receipt_id, status="FAILED", last_error=claim_error)
        return {"duplicate_failed": True}
    if handle is None:  # defensive: _acquire_claim contract
        raise RuntimeError("claim acquisition returned no handle")

    def finish(
        status: str,
        document_ids: list[str] | None = None,
        last_error: str | None = None,
    ) -> None:
        """Fenced completion: stale owners change nothing.

        A non-fencing failure (e.g. DB error mid-finish) releases the lease
        by backdating the heartbeat so the Celery retry can retake promptly.
        """
        try:
            finished = _finish_claim(
                engine,
                connection_id=connection_id,
                provider_message_id=provider_message_id,
                handle=handle,
                status=status,
                document_ids=document_ids,
                last_error=last_error,
            )
        except StaleClaimError:
            raise
        except Exception:
            _release_claim(
                engine,
                connection_id=connection_id,
                provider_message_id=provider_message_id,
                handle=handle,
            )
            raise
        if not finished:
            raise StaleClaimError(f"claim fenced out for message {provider_message_id}")

    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE integration_events SET status = 'PROCESSING', attempts = attempts + 1, "
                    "updated_at = now() WHERE id = :id"
                ),
                {"id": str(receipt_id)},
            )

        # History-only notifications: resolve changed messages at processing time.
        if provider_message_id.startswith("history:"):
            page = adapter.list_history_since(connection["history_cursor"])
            created = 0
            for message_id in page.message_ids:
                with engine.begin() as conn:
                    inserted = conn.execute(
                        text(
                            "INSERT INTO integration_events "
                            "(tenant_id, connection_id, provider_event_id, provider_message_id) "
                            "VALUES (:t, :c, :eid, :mid) "
                            "ON CONFLICT (connection_id, provider_event_id) DO NOTHING RETURNING id"
                        ),
                        {
                            "t": str(tenant_id),
                            "c": str(connection_id),
                            "eid": f"reconcile:{connection['history_cursor']}:{message_id}",
                            "mid": message_id,
                        },
                    ).first()
                if inserted is not None:
                    created += 1
            if page.next_cursor:
                with engine.begin() as conn:
                    conn.execute(
                        text(
                            "UPDATE integration_connections SET history_cursor = :cursor, "
                            "updated_at = now() WHERE id = :id"
                        ),
                        {"cursor": page.next_cursor, "id": str(connection_id)},
                    )
            finish("COMPLETED", document_ids=[])
            _mark_receipt(engine, receipt_id, status="COMPLETED", document_ids=[])
            return {"history_resolved": created}

        message = adapter.fetch_message(provider_message_id)
        client_id = _resolve_client(engine, tenant_id, message.sender_email)
        if client_id is None:
            finish("FAILED", last_error="CLIENT_UNRESOLVED: sender not matched")
            _mark_receipt(
                engine,
                receipt_id,
                status="FAILED",
                last_error="CLIENT_UNRESOLVED: sender not matched",
            )
            logger.warning(
                "integration.client_unresolved",
                connection_id=str(connection_id),
                provider_message_id=provider_message_id,
                sender=message.sender_email,
            )
            return {"unresolved": True}

        from backend.domain.integrations.events import Attachment

        attachments: list[Attachment] = []
        for ref in message.attachments:
            _heartbeat_claim(
                engine,
                connection_id=connection_id,
                provider_message_id=provider_message_id,
                handle=handle,
            )
            attachments.append(
                Attachment(
                    filename=ref.filename,
                    data=adapter.fetch_attachment(provider_message_id, ref.attachment_id),
                    attachment_id=ref.attachment_id,
                )
            )
        if not attachments:
            finish("FAILED", last_error="NO_ATTACHMENTS")
            _mark_receipt(engine, receipt_id, status="FAILED", last_error="NO_ATTACHMENTS")
            return {"unresolved": True}

        _heartbeat_claim(
            engine,
            connection_id=connection_id,
            provider_message_id=provider_message_id,
            handle=handle,
        )
        documents = run_ingest(
            settings,
            tenant_id,
            client_id,
            message.sender_email or "",
            attachments,
            attachment_scope={
                "connection_id": str(connection_id),
                "provider_message_id": provider_message_id,
                "claim_token": handle.token,
                "claim_generation": handle.generation,
            },
        )
    except (StaleClaimError, MessageClaimBusy):
        raise
    except Exception:
        # Transient failure (e.g. provider 429/500): release the lease so the
        # Celery retry can promptly retake it as the new fenced owner.
        _release_claim(
            engine,
            connection_id=connection_id,
            provider_message_id=provider_message_id,
            handle=handle,
        )
        raise

    document_ids = [str(d["id"]) for d in documents]
    finish("COMPLETED", document_ids=document_ids)
    _mark_receipt(engine, receipt_id, status="COMPLETED", document_ids=document_ids)
    logger.info(
        "integration.message_processed",
        connection_id=str(connection_id),
        provider_message_id=provider_message_id,
        documents=len(document_ids),
    )
    return {"processed": True, "documents": len(document_ids)}


@app.task(name="ledgerops.integrations.process_message")
def process_message(event: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    engine = _owner_engine()
    try:
        return _process_one(engine, settings, event)
    finally:
        engine.dispose()


def reconcile_connection(engine: Engine, settings: Settings, connection: Any) -> int:
    """Discover missed notifications via provider history. Returns new receipts."""
    adapter = _adapter_for(str(connection["provider"]), settings)
    page = adapter.list_history_since(connection["history_cursor"])
    created = 0
    for message_id in page.message_ids:
        with engine.begin() as conn:
            inserted = conn.execute(
                text(
                    "INSERT INTO integration_events "
                    "(tenant_id, connection_id, provider_event_id, provider_message_id) "
                    "VALUES (:t, :c, :eid, :mid) "
                    "ON CONFLICT (connection_id, provider_event_id) DO NOTHING RETURNING id"
                ),
                {
                    "t": str(connection["tenant_id"]),
                    "c": str(connection["id"]),
                    "eid": f"reconcile:{connection['history_cursor']}:{message_id}",
                    "mid": message_id,
                },
            ).first()
            if inserted is None:
                continue
            conn.execute(
                text(
                    "INSERT INTO outbox_events "
                    "(tenant_id, aggregate_type, aggregate_id, event_type, payload, correlation_id) "
                    "VALUES (:t, 'integration_connection', :c, 'integration.message_received', "
                    "CAST(:payload AS jsonb), :corr)"
                ),
                {
                    "t": str(connection["tenant_id"]),
                    "c": str(connection["id"]),
                    "payload": json.dumps(
                        {
                            "receipt_id": str(inserted[0]),
                            "connection_id": str(connection["id"]),
                            "provider_message_id": message_id,
                            "provider_event_id": f"reconcile:{connection['history_cursor']}:{message_id}",
                        }
                    ),
                    "corr": None,
                },
            )
            created += 1
    if page.next_cursor:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE integration_connections SET history_cursor = :cursor, "
                    "updated_at = now() WHERE id = :id"
                ),
                {"cursor": page.next_cursor, "id": str(connection["id"])},
            )
    return created


def _active_connections(engine: Engine, provider: str) -> list[Any]:
    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT id, tenant_id, provider, external_mailbox_id, history_cursor, "
                    "watch_expires_at FROM integration_connections "
                    "WHERE status = 'ACTIVE' AND provider = :provider"
                ),
                {"provider": provider},
            )
            .mappings()
            .all()
        )
        return list(rows)


@app.task(name="ledgerops.integrations.reconcile")
def reconcile_tick() -> dict[str, int]:
    settings = get_settings()
    engine = _owner_engine()
    try:
        created = 0
        for connection in _active_connections(engine, "GMAIL"):
            created += reconcile_connection(engine, settings, connection)
        return {"created": created}
    finally:
        engine.dispose()


@app.task(name="ledgerops.integrations.renew_subscriptions")
def renew_subscriptions_tick() -> dict[str, int]:
    settings = get_settings()
    engine = _owner_engine()
    renewed = 0
    try:
        for connection in _active_connections(engine, "GMAIL"):
            expires = connection["watch_expires_at"]
            from datetime import UTC, datetime, timedelta

            if expires is not None and expires > datetime.now(UTC) + timedelta(days=1):
                continue
            adapter = _adapter_for("GMAIL", settings)
            new_expiry = adapter.renew_subscription(str(connection["external_mailbox_id"]))
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE integration_connections SET watch_expires_at = :exp, "
                        "updated_at = now() WHERE id = :id"
                    ),
                    {"exp": new_expiry, "id": str(connection["id"])},
                )
            renewed += 1
        return {"renewed": renewed}
    finally:
        engine.dispose()


register_route("integration.message_received", "ledgerops.integrations.process_message")
