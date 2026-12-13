"""Checklist templates, client instances, item status and evidence (T-4.6).

Mutations write their audit event in the caller's transaction (the request
session commits at the end of the request), mirroring the clients service.
Every query is tenant-scoped twice over: the session carries the tenant
context set by the auth dependency (RLS), and each statement also filters
``tenant_id`` explicitly, so a cross-tenant id simply does not exist and is
reported as 404 rather than 403.

Readiness is mandatory-item focused: ``mandatory_total`` counts required
template items, ``mandatory_satisfied`` counts those in a satisfied status
(RECEIVED, UNDER_REVIEW, ACCEPTED, WAIVED), ``mandatory_missing`` lists the
required items still NOT_REQUESTED / REQUESTED / REJECTED, ``waived_count``
counts waived mandatory items, and ``percent_satisfied`` is the satisfied
share rounded to 4 decimal places (``None`` when there are no mandatory
items at all).
"""

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from contracts.extraction.models import DocumentType
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.pagination import clamp_limit, decode_cursor, encode_cursor
from backend.application.policies.roles import Permission, has_permission
from backend.application.services import audit
from backend.infrastructure.errors import AppError

TEMPLATE_COLUMNS = "id, name, description, is_default, created_at, updated_at"
TEMPLATE_ITEM_COLUMNS = (
    "id, template_id, name, document_types, required, condition, sequence, created_at, updated_at"
)
CHECKLIST_COLUMNS = "id, client_id, period_id, template_id, created_at, updated_at"
ITEM_COLUMNS = (
    "id, checklist_id, template_item_id, status, reviewed_by, reviewed_at, "
    "waived_reason, created_at, updated_at"
)
EVIDENCE_COLUMNS = "id, checklist_item_id, document_id, linked_by, created_at"

_DOCUMENT_TYPES = frozenset(document_type.value for document_type in DocumentType)

SATISFIED_STATUSES = frozenset({"RECEIVED", "UNDER_REVIEW", "ACCEPTED", "WAIVED"})
MISSING_STATUSES = frozenset({"NOT_REQUESTED", "REQUESTED", "REJECTED"})
_REVIEWED_STATUSES = frozenset({"ACCEPTED", "REJECTED", "WAIVED"})


class ChecklistItemStatus(StrEnum):
    """Lifecycle of one instance item (mirrors the migration 0026 CHECK)."""

    NOT_REQUESTED = "NOT_REQUESTED"
    REQUESTED = "REQUESTED"
    RECEIVED = "RECEIVED"
    UNDER_REVIEW = "UNDER_REVIEW"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    WAIVED = "WAIVED"


@dataclass(frozen=True)
class TemplateItemInput:
    """One template item as supplied at template creation."""

    name: str
    document_types: Sequence[str] = ()
    required: bool = True
    condition: str | None = None
    sequence: int | None = None


def _not_found(kind: str) -> AppError:
    return AppError("NOT_FOUND", f"{kind} not found.", status_code=404)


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


def _readiness(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Mandatory-item readiness block for one checklist instance."""
    mandatory = [item for item in items if bool(item["required"])]
    satisfied = [item for item in mandatory if str(item["status"]) in SATISFIED_STATUSES]
    missing = [
        {"item_id": item["id"], "name": item["name"]}
        for item in mandatory
        if str(item["status"]) in MISSING_STATUSES
    ]
    total = len(mandatory)
    return {
        "mandatory_total": total,
        "mandatory_satisfied": len(satisfied),
        "mandatory_missing": missing,
        "waived_count": sum(1 for item in mandatory if str(item["status"]) == "WAIVED"),
        "percent_satisfied": round(len(satisfied) / total, 4) if total else None,
    }


async def _load_checklist(
    session: AsyncSession, *, tenant_id: uuid.UUID, checklist_id: uuid.UUID
) -> dict[str, Any]:
    row = await _fetchone(
        session,
        f"SELECT {CHECKLIST_COLUMNS} FROM client_checklists "  # noqa: S608
        "WHERE tenant_id = :t AND id = :c",
        {"t": str(tenant_id), "c": str(checklist_id)},
    )
    if row is None:
        raise _not_found("Checklist")
    return row


async def _load_item(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    checklist_id: uuid.UUID,
    item_id: uuid.UUID,
) -> dict[str, Any]:
    row = await _fetchone(
        session,
        f"SELECT {ITEM_COLUMNS} FROM checklist_items "  # noqa: S608
        "WHERE tenant_id = :t AND checklist_id = :c AND id = :i",
        {"t": str(tenant_id), "c": str(checklist_id), "i": str(item_id)},
    )
    if row is None:
        raise _not_found("Checklist item")
    return row


async def _load_merged_items(
    session: AsyncSession, *, tenant_id: uuid.UUID, checklist_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Instance items joined to their template-item fields, plus evidence ids."""
    items = await _fetchall(
        session,
        "SELECT ci.id, ci.checklist_id, ci.template_item_id, ci.status, "
        " ci.reviewed_by, ci.reviewed_at, ci.waived_reason, ci.created_at, ci.updated_at, "
        " ti.name, ti.required, ti.document_types, ti.condition, ti.sequence "
        "FROM checklist_items ci "
        "JOIN checklist_template_items ti "
        " ON ti.tenant_id = ci.tenant_id AND ti.id = ci.template_item_id "
        "WHERE ci.tenant_id = :t AND ci.checklist_id = :c "
        "ORDER BY ti.sequence ASC, ti.created_at ASC, ti.id ASC",
        {"t": str(tenant_id), "c": str(checklist_id)},
    )
    if not items:
        return items
    evidence = await _fetchall(
        session,
        f"SELECT {EVIDENCE_COLUMNS} FROM checklist_evidence "  # noqa: S608
        "WHERE tenant_id = :t AND checklist_item_id = ANY(:ids) "
        "ORDER BY created_at ASC, id ASC",
        {"t": str(tenant_id), "ids": [str(item["id"]) for item in items]},
    )
    by_item: dict[str, list[dict[str, Any]]] = {}
    for link in evidence:
        by_item.setdefault(str(link["checklist_item_id"]), []).append(link)
    for item in items:
        links = by_item.get(str(item["id"]), [])
        item["evidence"] = links
        item["evidence_document_ids"] = [link["document_id"] for link in links]
    return items


async def _instance_dict(
    session: AsyncSession, *, tenant_id: uuid.UUID, row: Mapping[str, Any]
) -> dict[str, Any]:
    items = await _load_merged_items(
        session, tenant_id=tenant_id, checklist_id=uuid.UUID(str(row["id"]))
    )
    return {**dict(row), "readiness": _readiness(items)}


async def _detail_dict(
    session: AsyncSession, *, tenant_id: uuid.UUID, row: Mapping[str, Any]
) -> dict[str, Any]:
    items = await _load_merged_items(
        session, tenant_id=tenant_id, checklist_id=uuid.UUID(str(row["id"]))
    )
    return {**dict(row), "items": items, "readiness": _readiness(items)}


async def _load_template_items(
    session: AsyncSession, *, tenant_id: uuid.UUID, template_id: uuid.UUID
) -> list[dict[str, Any]]:
    return await _fetchall(
        session,
        f"SELECT {TEMPLATE_ITEM_COLUMNS} FROM checklist_template_items "  # noqa: S608
        "WHERE tenant_id = :t AND template_id = :template "
        "ORDER BY sequence ASC, created_at ASC, id ASC",
        {"t": str(tenant_id), "template": str(template_id)},
    )


async def _template_dict(
    session: AsyncSession, *, tenant_id: uuid.UUID, row: Mapping[str, Any]
) -> dict[str, Any]:
    items = await _load_template_items(
        session, tenant_id=tenant_id, template_id=uuid.UUID(str(row["id"]))
    )
    return {**dict(row), "items": items}


def _validated_document_types(items: Sequence[TemplateItemInput]) -> None:
    for item in items:
        for document_type in item.document_types:
            if document_type not in _DOCUMENT_TYPES:
                raise AppError(
                    "VALIDATION_ERROR",
                    f"Unknown document type: {document_type}",
                    status_code=422,
                )


async def create_template(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    name: str,
    description: str | None,
    is_default: bool,
    items: Sequence[TemplateItemInput],
) -> dict[str, Any]:
    """Create a template and its items; ``sequence`` defaults to the index."""
    _validated_document_types(items)

    row = await _fetchone(
        session,
        f"INSERT INTO checklist_templates (tenant_id, name, description, is_default) "  # noqa: S608
        "VALUES (:t, :name, :description, :is_default) "
        f"RETURNING {TEMPLATE_COLUMNS}",
        {
            "t": str(tenant_id),
            "name": name,
            "description": description,
            "is_default": is_default,
        },
    )
    if row is None:  # pragma: no cover - INSERT ... RETURNING always yields a row
        raise AppError("INTERNAL_ERROR", "Template creation failed.", status_code=500)
    template_id = uuid.UUID(str(row["id"]))

    for index, item in enumerate(items):
        await _fetchone(
            session,
            "INSERT INTO checklist_template_items "  # noqa: S608
            "(tenant_id, template_id, name, document_types, required, condition, sequence) "
            "VALUES (:t, :template, :name, CAST(:document_types AS jsonb), :required, "
            " :condition, :sequence) "
            f"RETURNING {TEMPLATE_ITEM_COLUMNS}",
            {
                "t": str(tenant_id),
                "template": str(template_id),
                "name": item.name,
                "document_types": json.dumps(list(item.document_types)),
                "required": item.required,
                "condition": item.condition,
                "sequence": index if item.sequence is None else item.sequence,
            },
        )

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="checklist.template_created",
        resource_type="checklist_template",
        resource_id=template_id,
        after={
            "name": name,
            "is_default": is_default,
            "item_count": len(items),
        },
    )
    return await _template_dict(session, tenant_id=tenant_id, row=row)


async def list_templates(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    limit: int,
    cursor: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    size = clamp_limit(limit)
    sql = f"SELECT {TEMPLATE_COLUMNS} FROM checklist_templates WHERE tenant_id = :t"  # noqa: S608
    params: dict[str, Any] = {"t": str(tenant_id), "limit": size + 1}
    if cursor:
        cursor_at, cursor_id = decode_cursor(cursor)
        sql += " AND (created_at, id) < (:cursor_at, :cursor_id)"
        params["cursor_at"] = cursor_at
        params["cursor_id"] = str(cursor_id)
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"

    rows = await _fetchall(session, sql, params)
    has_more = len(rows) > size
    page = rows[:size]
    items = [await _template_dict(session, tenant_id=tenant_id, row=row) for row in page]
    next_cursor = (
        encode_cursor(page[-1]["created_at"], page[-1]["id"]) if has_more and page else None
    )
    return items, next_cursor


async def get_template(
    session: AsyncSession, *, tenant_id: uuid.UUID, template_id: uuid.UUID
) -> dict[str, Any]:
    row = await _fetchone(
        session,
        f"SELECT {TEMPLATE_COLUMNS} FROM checklist_templates "  # noqa: S608
        "WHERE tenant_id = :t AND id = :template",
        {"t": str(tenant_id), "template": str(template_id)},
    )
    if row is None:
        raise _not_found("Checklist template")
    return await _template_dict(session, tenant_id=tenant_id, row=row)


async def instantiate_checklist(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    client_id: uuid.UUID,
    template_id: uuid.UUID,
    period_id: uuid.UUID | None,
) -> tuple[dict[str, Any], bool]:
    """Create the (client, period, template) instance, or return the existing one.

    Returns ``(detail, created)``. Client, period-belonging-to-client and
    template must all exist in this tenant, else 404.
    """
    client = await _fetchone(
        session,
        "SELECT id FROM clients WHERE tenant_id = :t AND id = :client",
        {"t": str(tenant_id), "client": str(client_id)},
    )
    if client is None:
        raise _not_found("Client")

    template = await _fetchone(
        session,
        "SELECT id FROM checklist_templates WHERE tenant_id = :t AND id = :template",
        {"t": str(tenant_id), "template": str(template_id)},
    )
    if template is None:
        raise _not_found("Checklist template")

    if period_id is not None:
        period = await _fetchone(
            session,
            "SELECT id FROM accounting_periods "
            "WHERE tenant_id = :t AND id = :period AND client_id = :client",
            {
                "t": str(tenant_id),
                "period": str(period_id),
                "client": str(client_id),
            },
        )
        if period is None:
            raise _not_found("Accounting period")

    period_clause = "period_id IS NULL" if period_id is None else "period_id = :period"
    existing = await _fetchone(
        session,
        f"SELECT {CHECKLIST_COLUMNS} FROM client_checklists "  # noqa: S608
        f"WHERE tenant_id = :t AND client_id = :client AND template_id = :template "
        f"AND {period_clause} ORDER BY created_at ASC, id ASC LIMIT 1",
        {
            "t": str(tenant_id),
            "client": str(client_id),
            "template": str(template_id),
            "period": str(period_id) if period_id is not None else None,
        },
    )
    if existing is not None:
        return await _detail_dict(session, tenant_id=tenant_id, row=existing), False

    row = await _fetchone(
        session,
        "INSERT INTO client_checklists (tenant_id, client_id, period_id, template_id) "  # noqa: S608
        "VALUES (:t, :client, :period, :template) "
        f"RETURNING {CHECKLIST_COLUMNS}",
        {
            "t": str(tenant_id),
            "client": str(client_id),
            "period": str(period_id) if period_id is not None else None,
            "template": str(template_id),
        },
    )
    if row is None:  # pragma: no cover - INSERT ... RETURNING always yields a row
        raise AppError("INTERNAL_ERROR", "Checklist creation failed.", status_code=500)
    checklist_id = uuid.UUID(str(row["id"]))

    for template_item in await _load_template_items(
        session, tenant_id=tenant_id, template_id=template_id
    ):
        await _fetchone(
            session,
            "INSERT INTO checklist_items "  # noqa: S608
            "(tenant_id, checklist_id, template_item_id, status) "
            "VALUES (:t, :checklist, :template_item, 'NOT_REQUESTED') "
            f"RETURNING {ITEM_COLUMNS}",
            {
                "t": str(tenant_id),
                "checklist": str(checklist_id),
                "template_item": str(template_item["id"]),
            },
        )

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="checklist.created",
        resource_type="client_checklist",
        resource_id=checklist_id,
        after={
            "client_id": str(client_id),
            "period_id": str(period_id) if period_id is not None else None,
            "template_id": str(template_id),
        },
    )
    return await _detail_dict(session, tenant_id=tenant_id, row=row), True


async def list_checklists(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    limit: int,
    cursor: str | None,
    client_id: uuid.UUID | None = None,
    period_id: uuid.UUID | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    size = clamp_limit(limit)
    sql = f"SELECT {CHECKLIST_COLUMNS} FROM client_checklists WHERE tenant_id = :t"  # noqa: S608
    params: dict[str, Any] = {"t": str(tenant_id), "limit": size + 1}
    if client_id is not None:
        sql += " AND client_id = :client"
        params["client"] = str(client_id)
    if period_id is not None:
        sql += " AND period_id = :period"
        params["period"] = str(period_id)
    if cursor:
        cursor_at, cursor_id = decode_cursor(cursor)
        sql += " AND (created_at, id) < (:cursor_at, :cursor_id)"
        params["cursor_at"] = cursor_at
        params["cursor_id"] = str(cursor_id)
    sql += " ORDER BY created_at DESC, id DESC LIMIT :limit"

    rows = await _fetchall(session, sql, params)
    has_more = len(rows) > size
    page = rows[:size]
    items = [await _instance_dict(session, tenant_id=tenant_id, row=row) for row in page]
    next_cursor = (
        encode_cursor(page[-1]["created_at"], page[-1]["id"]) if has_more and page else None
    )
    return items, next_cursor


async def get_checklist(
    session: AsyncSession, *, tenant_id: uuid.UUID, checklist_id: uuid.UUID
) -> dict[str, Any]:
    row = await _load_checklist(session, tenant_id=tenant_id, checklist_id=checklist_id)
    return await _detail_dict(session, tenant_id=tenant_id, row=row)


async def patch_item_status(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    actor_role: object,
    manager_can_approve: bool,
    checklist_id: uuid.UUID,
    item_id: uuid.UUID,
    status: ChecklistItemStatus,
    waive_reason: str | None,
) -> dict[str, Any]:
    """Move one item to ``status`` and return its merged detail row.

    WAIVED additionally requires APPROVE_DOCUMENTS (403) and a non-empty
    ``waive_reason`` (422); permission is checked first. ACCEPTED, REJECTED
    and WAIVED stamp ``reviewed_by`` / ``reviewed_at`` with the actor.
    """
    await _load_checklist(session, tenant_id=tenant_id, checklist_id=checklist_id)
    current = await _load_item(
        session, tenant_id=tenant_id, checklist_id=checklist_id, item_id=item_id
    )
    before_status = str(current["status"])

    normalized_reason: str | None = None
    if status is ChecklistItemStatus.WAIVED:
        if not has_permission(
            actor_role, Permission.APPROVE_DOCUMENTS, manager_can_approve=manager_can_approve
        ):
            raise AppError(
                "FORBIDDEN",
                "Your role does not allow waiving checklist items.",
                status_code=403,
            )
        normalized_reason = waive_reason.strip() if waive_reason else ""
        if not normalized_reason:
            raise AppError(
                "VALIDATION_ERROR",
                "A waived checklist item requires a waive_reason.",
                status_code=422,
            )

    assignments: list[str] = ["status = :status", "updated_at = now()"]
    params: dict[str, Any] = {
        "t": str(tenant_id),
        "checklist": str(checklist_id),
        "item": str(item_id),
        "status": status.value,
    }
    if status.value in _REVIEWED_STATUSES:
        assignments.append("reviewed_by = :reviewer")
        assignments.append("reviewed_at = now()")
        params["reviewer"] = str(actor_id)
    if normalized_reason is not None:
        assignments.append("waived_reason = :waive_reason")
        params["waive_reason"] = normalized_reason

    await _fetchone(
        session,
        f"UPDATE checklist_items SET {', '.join(assignments)} "  # noqa: S608
        "WHERE tenant_id = :t AND checklist_id = :checklist AND id = :item "
        f"RETURNING {ITEM_COLUMNS}",
        params,
    )

    after: dict[str, Any] = {"status": status.value, "checklist_id": str(checklist_id)}
    if normalized_reason is not None:
        after["waived_reason"] = normalized_reason
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="checklist.item_status_changed",
        resource_type="checklist_item",
        resource_id=item_id,
        before={"status": before_status},
        after=after,
    )

    items = await _load_merged_items(session, tenant_id=tenant_id, checklist_id=checklist_id)
    merged = next(item for item in items if str(item["id"]) == str(item_id))
    return merged


async def link_evidence(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    checklist_id: uuid.UUID,
    item_id: uuid.UUID,
    document_id: uuid.UUID,
) -> tuple[dict[str, Any], bool]:
    """Link a document as evidence; idempotent per (item, document).

    Returns ``(evidence, created)``. Linking flips a NOT_REQUESTED or
    REQUESTED item to RECEIVED.
    """
    await _load_checklist(session, tenant_id=tenant_id, checklist_id=checklist_id)
    current = await _load_item(
        session, tenant_id=tenant_id, checklist_id=checklist_id, item_id=item_id
    )
    document = await _fetchone(
        session,
        "SELECT id FROM documents WHERE tenant_id = :t AND id = :document",
        {"t": str(tenant_id), "document": str(document_id)},
    )
    if document is None:
        raise _not_found("Document")

    existing = await _fetchone(
        session,
        f"SELECT {EVIDENCE_COLUMNS} FROM checklist_evidence "  # noqa: S608
        "WHERE tenant_id = :t AND checklist_item_id = :item AND document_id = :document",
        {"t": str(tenant_id), "item": str(item_id), "document": str(document_id)},
    )
    if existing is not None:
        return (
            {**existing, "checklist_id": str(checklist_id), "item_status": current["status"]},
            False,
        )

    row = await _fetchone(
        session,
        "INSERT INTO checklist_evidence "  # noqa: S608
        "(tenant_id, checklist_item_id, document_id, linked_by) "
        "VALUES (:t, :item, :document, :actor) "
        f"RETURNING {EVIDENCE_COLUMNS}",
        {
            "t": str(tenant_id),
            "item": str(item_id),
            "document": str(document_id),
            "actor": str(actor_id),
        },
    )
    if row is None:  # pragma: no cover - INSERT ... RETURNING always yields a row
        raise AppError("INTERNAL_ERROR", "Evidence linking failed.", status_code=500)
    evidence_id = uuid.UUID(str(row["id"]))

    before_status = str(current["status"])
    after_status = before_status
    if before_status in ("NOT_REQUESTED", "REQUESTED"):
        after_status = "RECEIVED"
        await _fetchone(
            session,
            "UPDATE checklist_items SET status = 'RECEIVED', updated_at = now() "  # noqa: S608
            "WHERE tenant_id = :t AND checklist_id = :checklist AND id = :item "
            f"RETURNING {ITEM_COLUMNS}",
            {"t": str(tenant_id), "checklist": str(checklist_id), "item": str(item_id)},
        )

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="checklist.evidence_linked",
        resource_type="checklist_evidence",
        resource_id=evidence_id,
        before={"status": before_status},
        after={
            "checklist_id": str(checklist_id),
            "checklist_item_id": str(item_id),
            "document_id": str(document_id),
            "status": after_status,
        },
    )
    return {**row, "checklist_id": str(checklist_id), "item_status": after_status}, True


async def delete_evidence(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    checklist_id: uuid.UUID,
    item_id: uuid.UUID,
    evidence_id: uuid.UUID,
) -> None:
    """Remove one evidence link; 404 when the link is not under this item."""
    await _load_checklist(session, tenant_id=tenant_id, checklist_id=checklist_id)
    await _load_item(session, tenant_id=tenant_id, checklist_id=checklist_id, item_id=item_id)
    current = await _fetchone(
        session,
        f"SELECT {EVIDENCE_COLUMNS} FROM checklist_evidence "  # noqa: S608
        "WHERE tenant_id = :t AND checklist_item_id = :item AND id = :evidence",
        {"t": str(tenant_id), "item": str(item_id), "evidence": str(evidence_id)},
    )
    if current is None:
        raise _not_found("Checklist evidence")

    await _fetchone(
        session,
        "DELETE FROM checklist_evidence "  # noqa: S608
        "WHERE tenant_id = :t AND checklist_item_id = :item AND id = :evidence "
        f"RETURNING {EVIDENCE_COLUMNS}",
        {"t": str(tenant_id), "item": str(item_id), "evidence": str(evidence_id)},
    )
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="checklist.evidence_unlinked",
        resource_type="checklist_evidence",
        resource_id=evidence_id,
        before={
            "checklist_id": str(checklist_id),
            "checklist_item_id": str(item_id),
            "document_id": str(current["document_id"]),
        },
    )
