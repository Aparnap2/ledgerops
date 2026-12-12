"""Missing-document follow-ups (T-4.7, SOP-007).

Lifecycle: DRAFT -> APPROVED -> SENT -> DELIVERED -> RESPONDED -> CLOSED,
with SEND_FAILED when the email adapter raises (a failed send may be
retried from SEND_FAILED; each attempt consumes a new deterministic
provider message id). Sending requires prior approval, and closing
requires linkage to a received tenant document.

AI may draft subject/body text on the caller's behalf, but the server
never invents amounts, dates or other facts: ``subject`` and ``body``
are stored exactly as the user supplied them, verbatim.

Mutations write their audit event in the caller's transaction (the
request session commits at the end of the request), mirroring the
checklists service. Every query is tenant-scoped twice over: the
session carries the tenant context set by the auth dependency (RLS),
and each statement also filters ``tenant_id`` explicitly, so a
cross-tenant id simply does not exist and is reported as 404.

Delivery/response callbacks are idempotent per (event type,
provider_message_id): the SENT event already carries the provider
message id returned by the adapter, so dedupe is scoped by event type
(a first delivery echoing the sent message id must still transition),
and the callback id is also recorded in the event payload. The partial
unique index on ``(tenant_id, provider_message_id)`` backs the
pre-checks; a provider id already present on another event is kept in
the payload only, never re-inserted into the indexed column.
"""

import json
import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.pagination import clamp_limit, decode_cursor, encode_cursor
from backend.application.services import audit
from backend.domain.checklists.service import link_evidence
from backend.domain.followups.adapter import EmailAdapter, StubEmailAdapter
from backend.infrastructure.errors import AppError

FOLLOWUP_COLUMNS = (
    "id, tenant_id, client_id, checklist_id, checklist_item_id, subject, body, "
    "channel, status, created_by, approved_by, approved_at, sent_at, delivered_at, "
    "responded_at, closed_at, closed_by_document_id, created_at, updated_at"
)
EVENT_COLUMNS = "id, tenant_id, follow_up_id, event_type, provider_message_id, payload, created_at"


class FollowUpStatus(StrEnum):
    """Lifecycle of one follow-up (mirrors the migration 0027 CHECK)."""

    DRAFT = "DRAFT"
    APPROVED = "APPROVED"
    SENT = "SENT"
    DELIVERED = "DELIVERED"
    RESPONDED = "RESPONDED"
    CLOSED = "CLOSED"
    SEND_FAILED = "SEND_FAILED"


class FollowUpChannel(StrEnum):
    """Delivery channel of one follow-up (only EMAIL is frozen today)."""

    EMAIL = "EMAIL"


class FollowUpEventType(StrEnum):
    """Append-only follow-up event kinds (mirrors the migration 0027 CHECK)."""

    CREATED = "CREATED"
    APPROVED = "APPROVED"
    SENT = "SENT"
    DELIVERY_RECORDED = "DELIVERY_RECORDED"
    RESPONSE_RECORDED = "RESPONSE_RECORDED"
    CLOSED = "CLOSED"
    SEND_FAILED = "SEND_FAILED"


def _not_found(kind: str) -> AppError:
    return AppError("NOT_FOUND", f"{kind} not found.", status_code=404)


def _conflict(message: str) -> AppError:
    return AppError("INVALID_TRANSITION", message, status_code=409)


def _validation(message: str) -> AppError:
    return AppError("VALIDATION_ERROR", message, status_code=422)


async def _fetchone(
    session: AsyncSession, sql: str, params: dict[str, Any]
) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row is not None else None


async def _fetchall(
    session: AsyncSession, sql: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    rows = (await session.execute(text(sql), params)).mappings().all()
    return [dict(row) for row in rows]


async def _load_follow_up(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    follow_up_id: uuid.UUID,
    for_update: bool = False,
) -> dict[str, Any]:
    suffix = " FOR UPDATE" if for_update else ""
    row = await _fetchone(
        session,
        f"SELECT {FOLLOWUP_COLUMNS} FROM follow_ups "  # noqa: S608
        f"WHERE tenant_id = :t AND id = :follow_up{suffix}",
        {"t": str(tenant_id), "follow_up": str(follow_up_id)},
    )
    if row is None:
        raise _not_found("Follow-up")
    return row


async def _load_events(
    session: AsyncSession, *, tenant_id: uuid.UUID, follow_up_id: uuid.UUID
) -> list[dict[str, Any]]:
    return await _fetchall(
        session,
        f"SELECT {EVENT_COLUMNS} FROM follow_up_events "  # noqa: S608
        "WHERE tenant_id = :t AND follow_up_id = :follow_up "
        "ORDER BY created_at ASC, id ASC",
        {"t": str(tenant_id), "follow_up": str(follow_up_id)},
    )


async def _provider_column_value(
    session: AsyncSession, *, tenant_id: uuid.UUID, provider_message_id: str
) -> str | None:
    """Return the id for the indexed column, or None when already present.

    The partial unique index forbids repeating a provider id on a second
    event row, so a callback echoing an id already recorded (for example
    the SENT event's id) keeps the id in the payload only.
    """
    existing = await _fetchone(
        session,
        "SELECT id FROM follow_up_events "
        "WHERE tenant_id = :t AND provider_message_id = :provider LIMIT 1",
        {"t": str(tenant_id), "provider": provider_message_id},
    )
    return None if existing is not None else provider_message_id


async def _insert_event(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    follow_up_id: uuid.UUID,
    event_type: FollowUpEventType,
    provider_message_id: str | None,
    payload: dict[str, Any],
) -> None:
    await _fetchone(
        session,
        "INSERT INTO follow_up_events "  # noqa: S608
        "(tenant_id, follow_up_id, event_type, provider_message_id, payload) "
        "VALUES (:t, :follow_up, :event_type, :provider, CAST(:payload AS jsonb)) "
        f"RETURNING {EVENT_COLUMNS}",
        {
            "t": str(tenant_id),
            "follow_up": str(follow_up_id),
            "event_type": event_type.value,
            "provider": provider_message_id,
            "payload": json.dumps(payload),
        },
    )


async def _find_callback_event(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    follow_up_id: uuid.UUID,
    event_type: FollowUpEventType,
    provider_message_id: str,
) -> dict[str, Any] | None:
    """Existing event of this type carrying the callback's provider id.

    Checks the indexed column first, then the payload copy recorded when
    the id was already present on an earlier event (see module docstring).
    """
    row = await _fetchone(
        session,
        f"SELECT {EVENT_COLUMNS} FROM follow_up_events "  # noqa: S608
        "WHERE tenant_id = :t AND follow_up_id = :follow_up AND event_type = :type "
        "AND provider_message_id = :provider "
        "ORDER BY created_at ASC, id ASC LIMIT 1",
        {
            "t": str(tenant_id),
            "follow_up": str(follow_up_id),
            "type": event_type.value,
            "provider": provider_message_id,
        },
    )
    if row is not None:
        return row
    return await _fetchone(
        session,
        f"SELECT {EVENT_COLUMNS} FROM follow_up_events "  # noqa: S608
        "WHERE tenant_id = :t AND follow_up_id = :follow_up AND event_type = :type "
        "AND payload ->> 'provider_message_id' = :provider "
        "ORDER BY created_at ASC, id ASC LIMIT 1",
        {
            "t": str(tenant_id),
            "follow_up": str(follow_up_id),
            "type": event_type.value,
            "provider": provider_message_id,
        },
    )


async def _load_document(
    session: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> dict[str, Any]:
    row = await _fetchone(
        session,
        "SELECT id FROM documents WHERE tenant_id = :t AND id = :document",
        {"t": str(tenant_id), "document": str(document_id)},
    )
    if row is None:
        raise _not_found("Document")
    return row


async def _link_checklist_evidence(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    follow_up: dict[str, Any],
    document_id: uuid.UUID,
) -> None:
    """Mirror checklist evidence semantics for a response-borne document.

    Links the document to the follow-up's checklist item idempotently and
    flips the item to RECEIVED when it was NOT_REQUESTED / REQUESTED.
    """
    checklist_id = follow_up.get("checklist_id")
    if checklist_id is None:
        item = await _fetchone(
            session,
            "SELECT checklist_id FROM checklist_items WHERE tenant_id = :t AND id = :item",
            {"t": str(tenant_id), "item": str(follow_up["checklist_item_id"])},
        )
        if item is None:  # pragma: no cover - FK guarantees the item exists
            raise _not_found("Checklist item")
        checklist_id = item["checklist_id"]
    await link_evidence(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        checklist_id=uuid.UUID(str(checklist_id)),
        item_id=uuid.UUID(str(follow_up["checklist_item_id"])),
        document_id=document_id,
    )


async def create_follow_up(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    client_id: uuid.UUID,
    checklist_id: uuid.UUID | None,
    checklist_item_id: uuid.UUID | None,
    subject: str,
    body: str,
    channel: str = FollowUpChannel.EMAIL.value,
) -> dict[str, Any]:
    """Create a DRAFT follow-up; subject/body are stored verbatim.

    Client must exist in this tenant (404). A checklist, when given, must
    exist (404) and belong to the client (422). A checklist item, when
    given, must exist (404) and belong to the checklist / that checklist's
    client (422).
    """
    if channel != FollowUpChannel.EMAIL.value:
        raise _validation(f"Unknown follow-up channel: {channel}")

    client = await _fetchone(
        session,
        "SELECT id FROM clients WHERE tenant_id = :t AND id = :client",
        {"t": str(tenant_id), "client": str(client_id)},
    )
    if client is None:
        raise _not_found("Client")

    if checklist_id is not None:
        checklist = await _fetchone(
            session,
            "SELECT id, client_id FROM client_checklists WHERE tenant_id = :t AND id = :checklist",
            {"t": str(tenant_id), "checklist": str(checklist_id)},
        )
        if checklist is None:
            raise _not_found("Checklist")
        if str(checklist["client_id"]) != str(client_id):
            raise _validation("Checklist does not belong to the client.")

    if checklist_item_id is not None:
        item = await _fetchone(
            session,
            "SELECT id, checklist_id FROM checklist_items WHERE tenant_id = :t AND id = :item",
            {"t": str(tenant_id), "item": str(checklist_item_id)},
        )
        if item is None:
            raise _not_found("Checklist item")
        if checklist_id is not None:
            if str(item["checklist_id"]) != str(checklist_id):
                raise _validation("Checklist item does not belong to the checklist.")
        else:
            owner = await _fetchone(
                session,
                "SELECT client_id FROM client_checklists WHERE tenant_id = :t AND id = :checklist",
                {"t": str(tenant_id), "checklist": str(item["checklist_id"])},
            )
            if owner is None or str(owner["client_id"]) != str(client_id):
                raise _validation("Checklist item does not belong to the client.")

    row = await _fetchone(
        session,
        "INSERT INTO follow_ups "  # noqa: S608
        "(tenant_id, client_id, checklist_id, checklist_item_id, subject, body, channel, "
        " status, created_by) "
        "VALUES (:t, :client, :checklist, :item, :subject, :body, :channel, 'DRAFT', :actor) "
        f"RETURNING {FOLLOWUP_COLUMNS}",
        {
            "t": str(tenant_id),
            "client": str(client_id),
            "checklist": str(checklist_id) if checklist_id is not None else None,
            "item": str(checklist_item_id) if checklist_item_id is not None else None,
            "subject": subject,
            "body": body,
            "channel": channel,
            "actor": str(actor_id),
        },
    )
    if row is None:  # pragma: no cover - INSERT ... RETURNING always yields a row
        raise AppError("INTERNAL_ERROR", "Follow-up creation failed.", status_code=500)
    follow_up_id = uuid.UUID(str(row["id"]))

    await _insert_event(
        session,
        tenant_id=tenant_id,
        follow_up_id=follow_up_id,
        event_type=FollowUpEventType.CREATED,
        provider_message_id=None,
        payload={"status": FollowUpStatus.DRAFT.value},
    )
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="followup.created",
        resource_type="follow_up",
        resource_id=follow_up_id,
        after={
            "status": FollowUpStatus.DRAFT.value,
            "client_id": str(client_id),
            "checklist_id": str(checklist_id) if checklist_id is not None else None,
            "checklist_item_id": str(checklist_item_id) if checklist_item_id is not None else None,
            "channel": channel,
        },
    )
    return row


async def list_follow_ups(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    limit: int,
    cursor: str | None,
    client_id: uuid.UUID | None = None,
    status_filter: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Keyset page of follow-ups, newest first, optionally filtered."""
    size = clamp_limit(limit)
    sql = f"SELECT {FOLLOWUP_COLUMNS} FROM follow_ups WHERE tenant_id = :t"  # noqa: S608
    params: dict[str, Any] = {"t": str(tenant_id), "limit": size + 1}
    if client_id is not None:
        sql += " AND client_id = :client"
        params["client"] = str(client_id)
    if status_filter is not None:
        sql += " AND status = :status"
        params["status"] = status_filter
    if cursor:
        cursor_at, cursor_id = decode_cursor(cursor)
        sql += " AND (created_at, id) < (:cursor_at, :cursor_id)"
        params["cursor_at"] = cursor_at
        params["cursor_id"] = str(cursor_id)
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"

    rows = await _fetchall(session, sql, params)
    has_more = len(rows) > size
    page = rows[:size]
    next_cursor = (
        encode_cursor(page[-1]["created_at"], page[-1]["id"]) if has_more and page else None
    )
    return page, next_cursor


async def get_follow_up(
    session: AsyncSession, *, tenant_id: uuid.UUID, follow_up_id: uuid.UUID
) -> dict[str, Any]:
    """One follow-up together with its full event history, oldest first."""
    row = await _load_follow_up(session, tenant_id=tenant_id, follow_up_id=follow_up_id)
    events = await _load_events(session, tenant_id=tenant_id, follow_up_id=follow_up_id)
    return {**row, "events": events}


async def approve_follow_up(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    follow_up_id: uuid.UUID,
) -> dict[str, Any]:
    """DRAFT -> APPROVED, stamping the approver; anything else is 409."""
    current = await _load_follow_up(
        session, tenant_id=tenant_id, follow_up_id=follow_up_id, for_update=True
    )
    before_status = str(current["status"])
    if before_status != FollowUpStatus.DRAFT.value:
        raise _conflict(f"Only a DRAFT follow-up can be approved (current: {before_status}).")

    row = await _fetchone(
        session,
        "UPDATE follow_ups SET status = 'APPROVED', approved_by = :actor, "  # noqa: S608
        "approved_at = now(), updated_at = now() "
        "WHERE tenant_id = :t AND id = :follow_up "
        f"RETURNING {FOLLOWUP_COLUMNS}",
        {"t": str(tenant_id), "follow_up": str(follow_up_id), "actor": str(actor_id)},
    )
    if row is None:  # pragma: no cover - row was just loaded FOR UPDATE
        raise _not_found("Follow-up")

    await _insert_event(
        session,
        tenant_id=tenant_id,
        follow_up_id=follow_up_id,
        event_type=FollowUpEventType.APPROVED,
        provider_message_id=None,
        payload={"status": FollowUpStatus.APPROVED.value},
    )
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="followup.approved",
        resource_type="follow_up",
        resource_id=follow_up_id,
        before={"status": before_status},
        after={"status": FollowUpStatus.APPROVED.value, "approved_by": str(actor_id)},
    )
    return row


async def send_follow_up(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    follow_up_id: uuid.UUID,
    adapter: EmailAdapter | None = None,
) -> dict[str, Any]:
    """APPROVED (or SEND_FAILED retry) -> SENT via the adapter.

    The attempt number is derived from prior SENT/SEND_FAILED events so
    the stub's provider message id stays deterministic and unique. On
    adapter failure the follow-up is persisted as SEND_FAILED (committed
    before raising, so the 502 response cannot roll the failure back)
    and an AppError with status 502 is raised.
    """
    current = await _load_follow_up(
        session, tenant_id=tenant_id, follow_up_id=follow_up_id, for_update=True
    )
    before_status = str(current["status"])
    if before_status not in (FollowUpStatus.APPROVED.value, FollowUpStatus.SEND_FAILED.value):
        raise _conflict(f"Only an APPROVED follow-up can be sent (current: {before_status}).")

    attempts_row = await _fetchone(
        session,
        "SELECT COUNT(*) AS attempts FROM follow_up_events "
        "WHERE tenant_id = :t AND follow_up_id = :follow_up "
        "AND event_type IN ('SENT', 'SEND_FAILED')",
        {"t": str(tenant_id), "follow_up": str(follow_up_id)},
    )
    attempt_number = int(attempts_row["attempts"]) + 1 if attempts_row is not None else 1

    sender: EmailAdapter = adapter if adapter is not None else StubEmailAdapter()
    try:
        provider_message_id = sender.send(follow_up={**current, "send_attempt": attempt_number})
    except Exception as exc:
        await _fetchone(
            session,
            "UPDATE follow_ups SET status = 'SEND_FAILED', updated_at = now() "  # noqa: S608
            "WHERE tenant_id = :t AND id = :follow_up "
            f"RETURNING {FOLLOWUP_COLUMNS}",
            {"t": str(tenant_id), "follow_up": str(follow_up_id)},
        )
        await _insert_event(
            session,
            tenant_id=tenant_id,
            follow_up_id=follow_up_id,
            event_type=FollowUpEventType.SEND_FAILED,
            provider_message_id=None,
            payload={"error": str(exc), "send_attempt": attempt_number},
        )
        await audit.record(
            session,
            tenant_id=tenant_id,
            actor_type="USER",
            actor_id=actor_id,
            action="followup.send_failed",
            resource_type="follow_up",
            resource_id=follow_up_id,
            before={"status": before_status},
            after={"status": FollowUpStatus.SEND_FAILED.value, "error": str(exc)},
        )
        # Persist the failure before the 502 unwinds the request transaction.
        await session.commit()
        raise AppError(
            "EMAIL_SEND_FAILED",
            "The follow-up email could not be sent.",
            status_code=502,
        ) from exc

    row = await _fetchone(
        session,
        "UPDATE follow_ups SET status = 'SENT', sent_at = now(), updated_at = now() "  # noqa: S608
        "WHERE tenant_id = :t AND id = :follow_up "
        f"RETURNING {FOLLOWUP_COLUMNS}",
        {"t": str(tenant_id), "follow_up": str(follow_up_id)},
    )
    if row is None:  # pragma: no cover - row was just loaded FOR UPDATE
        raise _not_found("Follow-up")

    column_value = await _provider_column_value(
        session, tenant_id=tenant_id, provider_message_id=provider_message_id
    )
    await _insert_event(
        session,
        tenant_id=tenant_id,
        follow_up_id=follow_up_id,
        event_type=FollowUpEventType.SENT,
        provider_message_id=column_value,
        payload={
            "provider_message_id": provider_message_id,
            "channel": str(current["channel"]),
            "send_attempt": attempt_number,
        },
    )
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="followup.sent",
        resource_type="follow_up",
        resource_id=follow_up_id,
        before={"status": before_status},
        after={
            "status": FollowUpStatus.SENT.value,
            "provider_message_id": provider_message_id,
        },
    )
    return row


async def record_delivery(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    follow_up_id: uuid.UUID,
    provider_message_id: str,
) -> dict[str, Any]:
    """SENT -> DELIVERED on the provider delivery callback; idempotent.

    A repeat callback carrying an already-recorded delivery provider id
    returns the current follow-up unchanged (200, no second event). A
    fresh callback from any status other than SENT is 409.
    """
    current = await _load_follow_up(
        session, tenant_id=tenant_id, follow_up_id=follow_up_id, for_update=True
    )
    duplicate = await _find_callback_event(
        session,
        tenant_id=tenant_id,
        follow_up_id=follow_up_id,
        event_type=FollowUpEventType.DELIVERY_RECORDED,
        provider_message_id=provider_message_id,
    )
    if duplicate is not None:
        return current

    before_status = str(current["status"])
    if before_status != FollowUpStatus.SENT.value:
        raise _conflict(
            f"Delivery can only be recorded for a SENT follow-up (current: {before_status})."
        )

    row = await _fetchone(
        session,
        "UPDATE follow_ups SET status = 'DELIVERED', delivered_at = now(), "  # noqa: S608
        "updated_at = now() "
        "WHERE tenant_id = :t AND id = :follow_up "
        f"RETURNING {FOLLOWUP_COLUMNS}",
        {"t": str(tenant_id), "follow_up": str(follow_up_id)},
    )
    if row is None:  # pragma: no cover - row was just loaded FOR UPDATE
        raise _not_found("Follow-up")

    column_value = await _provider_column_value(
        session, tenant_id=tenant_id, provider_message_id=provider_message_id
    )
    await _insert_event(
        session,
        tenant_id=tenant_id,
        follow_up_id=follow_up_id,
        event_type=FollowUpEventType.DELIVERY_RECORDED,
        provider_message_id=column_value,
        payload={"provider_message_id": provider_message_id},
    )
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="followup.delivered",
        resource_type="follow_up",
        resource_id=follow_up_id,
        before={"status": before_status},
        after={
            "status": FollowUpStatus.DELIVERED.value,
            "provider_message_id": provider_message_id,
        },
    )
    return row


async def record_response(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    follow_up_id: uuid.UUID,
    provider_message_id: str,
    document_id: uuid.UUID | None,
) -> dict[str, Any]:
    """SENT/DELIVERED -> RESPONDED on the provider response callback.

    Idempotent per provider id (a repeat returns the current follow-up
    unchanged, so it cannot double-close). When ``document_id`` is given
    it must be a tenant document (404) and the follow-up then also
    closes (CLOSED, closed_by_document_id set); a linked checklist item
    gains the document as evidence.
    """
    current = await _load_follow_up(
        session, tenant_id=tenant_id, follow_up_id=follow_up_id, for_update=True
    )
    duplicate = await _find_callback_event(
        session,
        tenant_id=tenant_id,
        follow_up_id=follow_up_id,
        event_type=FollowUpEventType.RESPONSE_RECORDED,
        provider_message_id=provider_message_id,
    )
    if duplicate is not None:
        return current

    before_status = str(current["status"])
    if before_status not in (FollowUpStatus.SENT.value, FollowUpStatus.DELIVERED.value):
        raise _conflict(
            "A response can only be recorded for a SENT or DELIVERED follow-up "
            f"(current: {before_status})."
        )

    if document_id is not None:
        await _load_document(session, tenant_id=tenant_id, document_id=document_id)

    row = await _fetchone(
        session,
        "UPDATE follow_ups SET status = 'RESPONDED', responded_at = now(), "  # noqa: S608
        "updated_at = now() "
        "WHERE tenant_id = :t AND id = :follow_up "
        f"RETURNING {FOLLOWUP_COLUMNS}",
        {"t": str(tenant_id), "follow_up": str(follow_up_id)},
    )
    if row is None:  # pragma: no cover - row was just loaded FOR UPDATE
        raise _not_found("Follow-up")

    column_value = await _provider_column_value(
        session, tenant_id=tenant_id, provider_message_id=provider_message_id
    )
    await _insert_event(
        session,
        tenant_id=tenant_id,
        follow_up_id=follow_up_id,
        event_type=FollowUpEventType.RESPONSE_RECORDED,
        provider_message_id=column_value,
        payload={
            "provider_message_id": provider_message_id,
            "document_id": str(document_id) if document_id is not None else None,
        },
    )
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="followup.responded",
        resource_type="follow_up",
        resource_id=follow_up_id,
        before={"status": before_status},
        after={
            "status": FollowUpStatus.RESPONDED.value,
            "provider_message_id": provider_message_id,
            "document_id": str(document_id) if document_id is not None else None,
        },
    )

    if document_id is None:
        return row

    closed_row = await _fetchone(
        session,
        "UPDATE follow_ups SET status = 'CLOSED', closed_at = now(), "  # noqa: S608
        "closed_by_document_id = :document, updated_at = now() "
        "WHERE tenant_id = :t AND id = :follow_up "
        f"RETURNING {FOLLOWUP_COLUMNS}",
        {
            "t": str(tenant_id),
            "follow_up": str(follow_up_id),
            "document": str(document_id),
        },
    )
    if closed_row is None:  # pragma: no cover - row was just loaded FOR UPDATE
        raise _not_found("Follow-up")

    await _insert_event(
        session,
        tenant_id=tenant_id,
        follow_up_id=follow_up_id,
        event_type=FollowUpEventType.CLOSED,
        provider_message_id=None,
        payload={"document_id": str(document_id)},
    )
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="followup.closed",
        resource_type="follow_up",
        resource_id=follow_up_id,
        before={"status": FollowUpStatus.RESPONDED.value},
        after={
            "status": FollowUpStatus.CLOSED.value,
            "closed_by_document_id": str(document_id),
        },
    )

    if current.get("checklist_item_id") is not None:
        await _link_checklist_evidence(
            session,
            tenant_id=tenant_id,
            actor_id=actor_id,
            follow_up=current,
            document_id=document_id,
        )
    return closed_row


async def close_follow_up(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    follow_up_id: uuid.UUID,
    document_id: uuid.UUID,
) -> dict[str, Any]:
    """Close a follow-up against a received tenant document.

    Allowed from SENT, DELIVERED, RESPONDED or APPROVED. Re-closing with
    the same document is a no-op (200); closing a CLOSED follow-up with a
    different document, or closing a DRAFT / SEND_FAILED one, is 409. An
    unknown document is 404.
    """
    current = await _load_follow_up(
        session, tenant_id=tenant_id, follow_up_id=follow_up_id, for_update=True
    )
    before_status = str(current["status"])

    if before_status == FollowUpStatus.CLOSED.value:
        if str(current["closed_by_document_id"]) == str(document_id):
            return current
        raise _conflict("Follow-up is already closed by a different document.")

    if before_status not in (
        FollowUpStatus.SENT.value,
        FollowUpStatus.DELIVERED.value,
        FollowUpStatus.RESPONDED.value,
        FollowUpStatus.APPROVED.value,
    ):
        raise _conflict(
            f"A follow-up in status {before_status} cannot be closed; it must be sent first."
        )

    await _load_document(session, tenant_id=tenant_id, document_id=document_id)

    row = await _fetchone(
        session,
        "UPDATE follow_ups SET status = 'CLOSED', closed_at = now(), "  # noqa: S608
        "closed_by_document_id = :document, updated_at = now() "
        "WHERE tenant_id = :t AND id = :follow_up "
        f"RETURNING {FOLLOWUP_COLUMNS}",
        {
            "t": str(tenant_id),
            "follow_up": str(follow_up_id),
            "document": str(document_id),
        },
    )
    if row is None:  # pragma: no cover - row was just loaded FOR UPDATE
        raise _not_found("Follow-up")

    await _insert_event(
        session,
        tenant_id=tenant_id,
        follow_up_id=follow_up_id,
        event_type=FollowUpEventType.CLOSED,
        provider_message_id=None,
        payload={"document_id": str(document_id)},
    )
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="followup.closed",
        resource_type="follow_up",
        resource_id=follow_up_id,
        before={"status": before_status},
        after={
            "status": FollowUpStatus.CLOSED.value,
            "closed_by_document_id": str(document_id),
        },
    )
    return row
