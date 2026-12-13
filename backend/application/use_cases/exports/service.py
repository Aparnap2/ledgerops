"""Approval-gated export generation (T-4.4, FR-015/FR-017).

Ordering invariants:

* The export is generated ONLY from ``approvals.approved_data`` — the
  immutable snapshot taken at approval time — never from mutable current
  extraction state.
* The artifact is persisted to storage BEFORE the document transition.
  The export-row update, the ``export.completed`` audit, the idempotency
  completion and the APPROVED -> EXPORTED transition (which commits) all
  share one transaction, so the row can only read SUCCEEDED and the
  document EXPORTED together; a transition failure rolls the row back and
  leaves at most an orphan artifact under the export's storage key.
* A storage failure marks the row FAILED (committed, with an
  ``export.failed`` audit) and clears the idempotency claim, so the same
  Idempotency-Key can retry the SAME export row. The document stays
  APPROVED and no transition is attempted.
* A replayed/succeeded key returns the existing row (200) before the
  APPROVED-status check, because a first success already moved the
  document to EXPORTED.
"""

import uuid
from collections.abc import Mapping
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.policies import TenantRole
from backend.application.services import audit
from backend.application.services import idempotency as idem
from backend.application.services.document_transitions import transition_document
from backend.application.use_cases.exports.models import ExportFormat, ExportRecord, ExportStatus
from backend.application.use_cases.exports.serialize import (
    sha256_hex,
    snapshot_to_csv,
    snapshot_to_json,
)
from backend.domain.workflows.state_machine import DocumentStatus, TransitionContext
from backend.infrastructure.errors import AppError
from backend.infrastructure.storage.base import StorageBackend, StorageError

logger = structlog.get_logger(__name__)

OPERATION = "document.export"

EXPORT_COLUMNS = (
    "id, tenant_id, document_id, approval_id, export_format, storage_key, "
    "content_hash, status, idempotency_key, error, created_by, created_at, updated_at"
)


def _export_dict(row: Any) -> dict[str, Any]:
    """JSON-safe export dict (DB-shaped keys) from a row mapping."""
    return ExportRecord.model_validate(dict(row)).model_dump(mode="json")


def _idem_body(record: dict[str, Any]) -> dict[str, Any]:
    """Stored idempotency body; carries ``export_id`` for replay lookup."""
    return {**record, "export_id": record["id"]}


async def _load_document_status(
    session: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> str:
    row = (
        await session.execute(
            text("SELECT status FROM documents WHERE tenant_id = :t AND id = :d"),
            {"t": str(tenant_id), "d": str(document_id)},
        )
    ).first()
    if row is None:
        raise AppError("NOT_FOUND", "Document not found.", status_code=404)
    return str(row.status)


async def _load_export_row(
    session: AsyncSession, *, tenant_id: uuid.UUID, export_id: uuid.UUID
) -> dict[str, Any] | None:
    row = (
        (
            await session.execute(
                text(
                    f"SELECT {EXPORT_COLUMNS} FROM exports "  # noqa: S608 - constant columns
                    "WHERE tenant_id = :t AND id = :id"
                ),
                {"t": str(tenant_id), "id": str(export_id)},
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row is not None else None


async def _load_export_by_key(
    session: AsyncSession, *, tenant_id: uuid.UUID, idempotency_key: str
) -> dict[str, Any] | None:
    row = (
        (
            await session.execute(
                text(
                    f"SELECT {EXPORT_COLUMNS} FROM exports "  # noqa: S608 - constant columns
                    "WHERE tenant_id = :t AND idempotency_key = :key"
                ),
                {"t": str(tenant_id), "key": idempotency_key},
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row is not None else None


async def _delete_claim(session: AsyncSession, *, tenant_id: uuid.UUID, key: str) -> None:
    """Drop an IN_PROGRESS idempotency claim so a FAILED export can retry."""
    await session.execute(
        text(
            "DELETE FROM idempotency_keys WHERE tenant_id = :t AND operation = :op "
            "AND key = :key AND status = 'IN_PROGRESS'"
        ),
        {"t": str(tenant_id), "op": OPERATION, "key": key},
    )


async def _resolve_approval(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    approval_id: uuid.UUID | None,
) -> tuple[uuid.UUID, dict[str, Any]]:
    """Resolve the governing APPROVE row and its immutable snapshot."""
    if approval_id is not None:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT id, document_id, decision, superseded_at, approved_data "
                        "FROM approvals WHERE tenant_id = :t AND id = :a"
                    ),
                    {"t": str(tenant_id), "a": str(approval_id)},
                )
            )
            .mappings()
            .first()
        )
        if row is None or str(row["document_id"]) != str(document_id):
            raise AppError("NOT_FOUND", "Approval not found.", status_code=404)
        if str(row["decision"]) != "APPROVE" or row["superseded_at"] is not None:
            raise AppError(
                "APPROVAL_REQUIRED",
                "Document has no valid approval for export.",
                status_code=403,
            )
    else:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT id, document_id, decision, superseded_at, approved_data "
                        "FROM approvals WHERE tenant_id = :t AND document_id = :d "
                        "AND decision = 'APPROVE' AND superseded_at IS NULL "
                        "ORDER BY created_at DESC, id DESC LIMIT 1"
                    ),
                    {"t": str(tenant_id), "d": str(document_id)},
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise AppError(
                "APPROVAL_REQUIRED",
                "Document has no valid approval for export.",
                status_code=403,
            )

    snapshot_raw = row["approved_data"]
    if not isinstance(snapshot_raw, Mapping):
        raise AppError(
            "APPROVAL_REQUIRED",
            "Document approval has no exportable snapshot.",
            status_code=403,
        )
    snapshot: dict[str, Any] = {str(k): v for k, v in snapshot_raw.items()}
    return uuid.UUID(str(row["id"])), snapshot


async def _replay_result(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    replay: idem.Replay,
    fallback_row: dict[str, Any] | None,
) -> tuple[dict[str, Any], int]:
    """Return the existing export row named by a replayed response body."""
    candidate = replay.body.get("export_id") or replay.body.get("id")
    row: dict[str, Any] | None = None
    if isinstance(candidate, str):
        try:
            row = await _load_export_row(
                session, tenant_id=tenant_id, export_id=uuid.UUID(candidate)
            )
        except ValueError:
            row = None
    if row is not None:
        return _export_dict(row), 200
    if fallback_row is not None:
        return _export_dict(fallback_row), 200
    return dict(replay.body), 200


async def load_export(
    session: AsyncSession, *, tenant_id: uuid.UUID, export_id: uuid.UUID
) -> dict[str, Any]:
    """Load one tenant-scoped export row as a JSON-safe dict (404 if absent)."""
    row = await _load_export_row(session, tenant_id=tenant_id, export_id=export_id)
    if row is None:
        raise AppError("NOT_FOUND", "Export not found.", status_code=404)
    return _export_dict(row)


async def load_export_for_download(
    session: AsyncSession, *, tenant_id: uuid.UUID, export_id: uuid.UUID
) -> dict[str, Any]:
    """Load a SUCCEEDED export ready to stream (409 EXPORT_NOT_READY else)."""
    record = await load_export(session, tenant_id=tenant_id, export_id=export_id)
    if record["status"] != ExportStatus.SUCCEEDED.value or not record.get("storage_key"):
        raise AppError(
            "EXPORT_NOT_READY",
            "Export artifact is not available.",
            status_code=409,
        )
    return record


async def create_export(
    session: AsyncSession,
    *,
    storage: StorageBackend,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    actor_role: TenantRole,
    document_id: uuid.UUID,
    approval_id: uuid.UUID | None,
    export_format: str,
    idempotency_key: str,
) -> tuple[dict[str, Any], int]:
    """Generate an export of the approved snapshot; return ``(record, status)``.

    Status is 201 for a fresh generation, 200 for an idempotent replay or a
    successful retry of a FAILED row.
    """
    try:
        fmt = ExportFormat(export_format.upper())
    except ValueError as exc:
        raise AppError(
            "VALIDATION_ERROR",
            f"Unsupported export format {export_format!r}.",
            status_code=422,
        ) from exc
    key = idempotency_key.strip()

    document_status = await _load_document_status(
        session, tenant_id=tenant_id, document_id=document_id
    )

    existing = await _load_export_by_key(session, tenant_id=tenant_id, idempotency_key=key)
    existing_status = str(existing["status"]) if existing is not None else None
    is_failed_retry = existing_status == ExportStatus.FAILED.value

    payload: dict[str, Any] = {
        "document_id": str(document_id),
        "approval_id": str(approval_id) if approval_id is not None else None,
        "format": fmt.value,
    }

    if is_failed_retry and existing is not None:
        if (
            str(existing["document_id"]) != str(document_id)
            or str(existing["export_format"]) != fmt.value
            or (approval_id is not None and str(existing["approval_id"]) != str(approval_id))
        ):
            raise AppError(
                "IDEMPOTENCY_KEY_REUSED",
                "This Idempotency-Key was already used with a different request.",
                status_code=409,
            )
        await _delete_claim(session, tenant_id=tenant_id, key=key)

    replay = await idem.begin(
        session,
        tenant_id=tenant_id,
        operation=OPERATION,
        key=key,
        payload=payload,
    )
    if replay is not None:
        return await _replay_result(
            session, tenant_id=tenant_id, replay=replay, fallback_row=existing
        )

    if existing is not None and existing_status == ExportStatus.SUCCEEDED.value:
        record = _export_dict(existing)
        await idem.complete(
            session,
            tenant_id=tenant_id,
            operation=OPERATION,
            key=key,
            status_code=200,
            body=_idem_body(record),
        )
        await session.commit()
        return record, 200

    resolved_approval_id, snapshot = await _resolve_approval(
        session,
        tenant_id=tenant_id,
        document_id=document_id,
        approval_id=approval_id,
    )
    if document_status not in (
        DocumentStatus.APPROVED.value,
        DocumentStatus.EXPORTED.value,
    ):
        # EXPORTED is allowed: a second format of the same live approval is
        # a legitimate new export job (the approval check above already
        # guarantees a non-superseded APPROVE snapshot exists).
        raise AppError(
            "APPROVAL_REQUIRED",
            "Document has no valid approval for export.",
            status_code=403,
        )

    if existing is not None:
        # FAILED retry or leftover PENDING: reuse the same export row.
        export_id = uuid.UUID(str(existing["id"]))
        await session.execute(
            text(
                "UPDATE exports SET status = 'PENDING', approval_id = :approval, "
                "export_format = :format, storage_key = NULL, content_hash = NULL, "
                "error = NULL, updated_at = now() "
                "WHERE tenant_id = :t AND id = :id"
            ),
            {
                "approval": str(resolved_approval_id),
                "format": fmt.value,
                "t": str(tenant_id),
                "id": str(export_id),
            },
        )
    else:
        export_id = uuid.uuid4()
        await session.execute(
            text(
                "INSERT INTO exports "
                "(id, tenant_id, document_id, approval_id, export_format, status, "
                " idempotency_key, created_by) "
                "VALUES (:id, :t, :document, :approval, :format, 'PENDING', :key, :actor)"
            ),
            {
                "id": str(export_id),
                "t": str(tenant_id),
                "document": str(document_id),
                "approval": str(resolved_approval_id),
                "format": fmt.value,
                "key": key,
                "actor": str(actor_id),
            },
        )

    if fmt is ExportFormat.CSV:
        data = snapshot_to_csv(snapshot)
        content_type = "text/csv"
    else:
        data = snapshot_to_json(snapshot)
        content_type = "application/json"
    content_hash = sha256_hex(data)
    storage_key = f"{tenant_id}/exports/{export_id}.{fmt.value.lower()}"

    try:
        await storage.put_bytes(
            key=storage_key,
            data=data,
            content_type=content_type,
            expected_sha256=content_hash,
        )
    except StorageError as exc:
        error_text = (str(exc) or type(exc).__name__)[:2000]
        await session.execute(
            text(
                "UPDATE exports SET status = 'FAILED', storage_key = NULL, "
                "content_hash = NULL, error = :error, updated_at = now() "
                "WHERE tenant_id = :t AND id = :id"
            ),
            {"error": error_text, "t": str(tenant_id), "id": str(export_id)},
        )
        await audit.record(
            session,
            tenant_id=tenant_id,
            actor_type="USER",
            actor_id=actor_id,
            action="export.failed",
            resource_type="export",
            resource_id=export_id,
            after={"export_id": str(export_id), "format": fmt.value, "error": error_text},
        )
        # A failed generation is not a completed idempotent response: clear
        # the claim so the same key can retry this FAILED row.
        await _delete_claim(session, tenant_id=tenant_id, key=key)
        await session.commit()
        raise AppError(
            "EXPORT_FAILED",
            "Export artifact could not be stored.",
            status_code=502,
            details={"export_id": str(export_id)},
        ) from exc

    updated = (
        (
            await session.execute(
                text(
                    "UPDATE exports SET status = 'SUCCEEDED', storage_key = :key, "  # noqa: S608 - constant column list
                    "content_hash = :hash, error = NULL, updated_at = now() "
                    f"WHERE tenant_id = :t AND id = :id RETURNING {EXPORT_COLUMNS}"
                ),
                {
                    "key": storage_key,
                    "hash": content_hash,
                    "t": str(tenant_id),
                    "id": str(export_id),
                },
            )
        )
        .mappings()
        .one()
    )
    record = _export_dict(updated)

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="export.completed",
        resource_type="export",
        resource_id=export_id,
        after={"export_id": str(export_id), "format": fmt.value, "sha256": content_hash},
    )

    response_status = 200 if is_failed_retry else 201
    await idem.complete(
        session,
        tenant_id=tenant_id,
        operation=OPERATION,
        key=key,
        status_code=response_status,
        body=_idem_body(record),
    )

    # Commits this transaction (export row + audits + idempotency) together
    # with the APPROVED -> EXPORTED transition and its status_changed audit.
    # An already-EXPORTED document keeps its state; just commit.
    if document_status == DocumentStatus.APPROVED.value:
        await transition_document(
            session,
            tenant_id=tenant_id,
            actor=TransitionContext(
                actor_id=actor_id,
                actor_type="USER",
                role=actor_role,
            ),
            document_id=document_id,
            target=DocumentStatus.EXPORTED,
        )
    else:
        await session.commit()

    logger.info(
        "export.completed",
        tenant_id=str(tenant_id),
        document_id=str(document_id),
        export_id=str(export_id),
        format=fmt.value,
        sha256=content_hash,
    )
    return record, response_status
