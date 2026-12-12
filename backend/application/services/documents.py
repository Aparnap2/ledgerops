"""Secure document intake (SOP-001).

Pipeline: resolve client/period in-tenant → extension allow-list → stream
to staging while hashing + size-capping + sniffing magic bytes → malware
scan hook → idempotency claim → move staging to the content-addressed key →
insert document + version + audit + outbox in one transaction → commit.
If the commit fails after the move, the final object is deleted
(compensating delete); a hard crash in that window can only orphan a
content-addressed object, never a half-written document row.
"""

from __future__ import annotations

import codecs
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import structlog
from sqlalchemy import text

from backend.application.services import audit, outbox
from backend.application.services import idempotency as idem
from backend.application.services.scanning import MalwareScanner
from backend.infrastructure.errors import AppError
from backend.infrastructure.storage.base import StorageBackend
from backend.infrastructure.storage.keys import build_content_key

logger = structlog.get_logger(__name__)

# extension -> (canonical mime, sniff family)
EXTENSIONS: dict[str, tuple[str, str]] = {
    "pdf": ("application/pdf", "pdf"),
    "png": ("image/png", "png"),
    "jpg": ("image/jpeg", "jpeg"),
    "jpeg": ("image/jpeg", "jpeg"),
    "gif": ("image/gif", "gif"),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "zip",
    ),
    "xlsx": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "zip",
    ),
    "csv": ("text/csv", "text"),
    "txt": ("text/plain", "text"),
}

DOCUMENT_COLUMNS = (
    "id, client_id, period_id, document_type, status, original_filename, mime_type, "
    "sha256, file_size_bytes, received_at, source_channel, created_at, updated_at"
)


class UploadError(AppError):
    pass


def sniff_family(prefix: bytes) -> str | None:
    """Identify the content family from magic bytes (None = unrecognized)."""
    if prefix.startswith(b"%PDF-"):
        return "pdf"
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if prefix.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if prefix.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if prefix.startswith(b"PK\x03\x04"):
        return "zip"
    if b"\x00" in prefix:
        return None
    try:
        codecs.getincrementaldecoder("utf-8")().decode(prefix, final=False)
    except UnicodeDecodeError:
        return None
    return "text"


class _UploadGate:
    """Async stream wrapper: size cap, prefix capture, early MIME abort."""

    def __init__(self, *, max_bytes: int, expected_family: str) -> None:
        self._max_bytes = max_bytes
        self._expected_family = expected_family
        self.size = 0
        self._prefix = bytearray()
        self._checked = False

    def _check_prefix(self) -> None:
        family = sniff_family(bytes(self._prefix))
        if family != self._expected_family:
            raise UploadError(
                "MIME_MISMATCH",
                f"File content does not match the declared type (expected {self._expected_family}).",
                status_code=422,
            )
        self._checked = True

    async def wrap(self, stream: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        async for chunk in stream:
            if not chunk:
                continue
            self.size += len(chunk)
            if self.size > self._max_bytes:
                raise UploadError(
                    "FILE_TOO_LARGE",
                    f"File exceeds the maximum size of {self._max_bytes} bytes.",
                    status_code=413,
                )
            if len(self._prefix) < 8192:
                self._prefix.extend(chunk[: 8192 - len(self._prefix)])
            if not self._checked and len(self._prefix) >= 8:
                self._check_prefix()
            yield chunk

    def final_check(self) -> None:
        if self.size == 0:
            raise UploadError("EMPTY_FILE", "The uploaded file is empty.", status_code=422)
        if not self._checked:
            self._check_prefix()


@dataclass(frozen=True)
class UploadOutcome:
    record: dict[str, Any] | None = None
    duplicate: bool = False
    replay: idem.Replay | None = None
    status_code: int = 201


def _document_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "client_id": row["client_id"],
        "period_id": row["period_id"],
        "document_type": row["document_type"],
        "status": row["status"],
        "original_filename": row["original_filename"],
        "mime_type": row["mime_type"],
        "sha256": row["sha256"],
        "file_size_bytes": row["file_size_bytes"],
        "received_at": row["received_at"],
        "source_channel": row["source_channel"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "duplicate": False,
    }


async def _resolve_client(session: object, tenant_id: uuid.UUID, client_id: uuid.UUID) -> None:
    row = (
        await session.execute(  # type: ignore[attr-defined]
            text("SELECT id FROM clients WHERE tenant_id = :t AND id = :c"),
            {"t": str(tenant_id), "c": str(client_id)},
        )
    ).first()
    if row is None:
        raise AppError("NOT_FOUND", "Client not found.", status_code=404)


async def _resolve_period(
    session: object, tenant_id: uuid.UUID, client_id: uuid.UUID, period_id: uuid.UUID
) -> None:
    row = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "SELECT id FROM accounting_periods "
                "WHERE tenant_id = :t AND id = :p AND client_id = :c"
            ),
            {"t": str(tenant_id), "p": str(period_id), "c": str(client_id)},
        )
    ).first()
    if row is None:
        raise AppError("NOT_FOUND", "Accounting period not found.", status_code=404)


async def upload_document(
    session: object,
    *,
    storage: StorageBackend,
    scanner: MalwareScanner,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    client_id: uuid.UUID,
    period_id: uuid.UUID | None,
    document_type: str | None,
    filename: str,
    stream: AsyncIterator[bytes],
    idempotency_key: str | None,
    max_bytes: int,
    source_channel: str = "WEB",
    received_from: str | None = None,
) -> UploadOutcome:
    await _resolve_client(session, tenant_id, client_id)
    if period_id is not None:
        await _resolve_period(session, tenant_id, client_id, period_id)

    original_filename = PurePosixPath(filename).name.strip()
    extension = original_filename.rsplit(".", 1)[-1].lower() if "." in original_filename else ""
    if not original_filename or extension not in EXTENSIONS:
        raise UploadError(
            "UNSUPPORTED_MEDIA_TYPE",
            f"File type '.{extension}' is not accepted. "
            f"Supported: {', '.join(sorted(EXTENSIONS))}.",
            status_code=415,
        )
    mime_type, family = EXTENSIONS[extension]

    staging_key = f"{tenant_id}/uploads/{uuid.uuid4().hex}.part"
    gate = _UploadGate(max_bytes=max_bytes, expected_family=family)
    moved = False
    final_key: str | None = None
    try:
        stored = await storage.put_stream(staging_key, gate.wrap(stream))
        gate.final_check()

        scan = await scanner.scan(staging_key, stored.sha256)
        if scan.status != "clean":
            logger.warning(
                "document.quarantined",
                tenant_id=str(tenant_id),
                sha256=stored.sha256,
                scan_status=scan.status,
            )
            raise UploadError(
                "MALWARE_DETECTED",
                "The uploaded file did not pass the security scan and was rejected.",
                status_code=422,
            )

        final_key = build_content_key(tenant_id, stored.sha256)

        if idempotency_key:
            replay = await idem.begin(
                session,
                tenant_id=tenant_id,
                operation="document.upload",
                key=idempotency_key,
                payload={
                    "client_id": str(client_id),
                    "period_id": str(period_id) if period_id else None,
                    "filename": original_filename,
                    "sha256": stored.sha256,
                    "size": stored.size_bytes,
                },
            )
            if replay is not None:
                return UploadOutcome(replay=replay, status_code=replay.status_code)

        existing = (
            (
                await session.execute(  # type: ignore[attr-defined]
                    text(
                        f"SELECT {DOCUMENT_COLUMNS} FROM documents "  # noqa: S608 - constant column list
                        "WHERE tenant_id = :t AND sha256 = :sha AND client_id = :c "
                        "ORDER BY created_at LIMIT 1"
                    ),
                    {"t": str(tenant_id), "sha": stored.sha256, "c": str(client_id)},
                )
            )
            .mappings()
            .first()
        )
        if existing is not None:
            record = _document_dict(existing)
            record["duplicate"] = True
            logger.info(
                "document.duplicate_detected",
                tenant_id=str(tenant_id),
                document_id=str(record["id"]),
                sha256=stored.sha256,
            )
            await audit.record(
                session,
                tenant_id=tenant_id,
                actor_type="USER" if actor_id else "SYSTEM",
                actor_id=actor_id,
                action="document.duplicate_detected",
                resource_type="document",
                resource_id=record["id"],
                after={"sha256": stored.sha256, "client_id": str(client_id)},
            )
            if idempotency_key:
                await idem.complete(
                    session,
                    tenant_id=tenant_id,
                    operation="document.upload",
                    key=idempotency_key,
                    status_code=200,
                    body=record,
                )
            await session.commit()  # type: ignore[attr-defined]
            return UploadOutcome(record=record, duplicate=True, status_code=200)

        document_id = uuid.uuid4()
        try:
            await storage.move(staging_key, final_key)
            moved = True
            row = (
                (
                    await session.execute(  # type: ignore[attr-defined]
                        text(
                            "INSERT INTO documents "  # noqa: S608 - constant column list
                            "(id, tenant_id, client_id, period_id, document_type, status, "
                            " original_filename, mime_type, storage_key, sha256, file_size_bytes, "
                            " source_channel, received_from, created_by) "
                            "VALUES (:id, :t, :c, :p, :dtype, 'RECEIVED', :fname, :mime, :key, "
                            " :sha, :size, :channel, :received_from, :actor) "
                            f"RETURNING {DOCUMENT_COLUMNS}"
                        ),
                        {
                            "id": str(document_id),
                            "t": str(tenant_id),
                            "c": str(client_id),
                            "p": str(period_id) if period_id else None,
                            "dtype": document_type,
                            "fname": original_filename,
                            "mime": mime_type,
                            "key": final_key,
                            "sha": stored.sha256,
                            "size": stored.size_bytes,
                            "channel": source_channel,
                            "received_from": received_from,
                            "actor": str(actor_id) if actor_id else None,
                        },
                    )
                )
                .mappings()
                .one()
            )
            version_id = (
                await session.execute(  # type: ignore[attr-defined]
                    text(
                        "INSERT INTO document_versions "
                        "(tenant_id, document_id, version_number, storage_key, sha256, created_by) "
                        "VALUES (:t, :d, 1, :key, :sha, :actor) RETURNING id"
                    ),
                    {
                        "t": str(tenant_id),
                        "d": str(document_id),
                        "key": final_key,
                        "sha": stored.sha256,
                        "actor": str(actor_id) if actor_id else None,
                    },
                )
            ).scalar_one()
            bindings = structlog.contextvars.get_contextvars()
            await session.execute(  # type: ignore[attr-defined]
                text(
                    "INSERT INTO processing_runs "
                    "(tenant_id, document_id, document_version_id, status, correlation_id) "
                    "VALUES (:t, :d, :v, 'QUEUED', :corr)"
                ),
                {
                    "t": str(tenant_id),
                    "d": str(document_id),
                    "v": str(version_id),
                    "corr": bindings.get("correlation_id")
                    if isinstance(bindings.get("correlation_id"), str)
                    else None,
                },
            )
            record = _document_dict(row)
            await audit.record(
                session,
                tenant_id=tenant_id,
                actor_type="USER" if actor_id else "SYSTEM",
                actor_id=actor_id,
                action="document.uploaded",
                resource_type="document",
                resource_id=document_id,
                after={**record, "storage_key": final_key},
            )
            await outbox.enqueue(
                session,
                tenant_id=tenant_id,
                aggregate_type="document",
                aggregate_id=document_id,
                event_type="document.uploaded",
                payload={
                    "document_id": str(document_id),
                    "client_id": str(client_id),
                    "period_id": str(period_id) if period_id else None,
                    "sha256": stored.sha256,
                    "mime_type": mime_type,
                    "status": "RECEIVED",
                },
            )
            if idempotency_key:
                await idem.complete(
                    session,
                    tenant_id=tenant_id,
                    operation="document.upload",
                    key=idempotency_key,
                    status_code=201,
                    body=record,
                )
            await session.commit()  # type: ignore[attr-defined]
        except BaseException:
            if moved and final_key is not None:
                # Compensating delete: the DB transaction did not commit, so
                # the moved object must not remain.
                try:
                    await storage.delete(final_key)
                except Exception:
                    logger.exception("document.compensating_delete_failed", key=final_key)
            raise

        logger.info(
            "document.uploaded",
            tenant_id=str(tenant_id),
            document_id=str(document_id),
            sha256=stored.sha256,
            size_bytes=stored.size_bytes,
        )
        return UploadOutcome(record=record)
    finally:
        # Staging cleanup on every path that did not move the object.
        if not moved:
            try:
                if await storage.exists(staging_key):
                    await storage.delete(staging_key)
            except Exception:
                logger.exception("document.staging_cleanup_failed", key=staging_key)


async def reprocess_document(
    session: object,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    document_id: uuid.UUID,
    actor_role: object = None,
    manager_can_approve: bool = False,
) -> dict[str, Any]:
    """Reset a FAILED document to RECEIVED with a fresh QUEUED run.

    The document row is locked FOR UPDATE, so concurrent reprocess calls
    serialise: the first resets and commits, the rest re-read RECEIVED and
    fail the state-machine check. The partial unique index on
    processing_runs is the backstop for one-active-run.
    """
    from backend.application.services.document_states import (
        DocumentStatus,
        TransitionContext,
        assert_guard,
        assert_transition,
    )

    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE tenant_id = :t AND id = :d FOR UPDATE"  # noqa: S608 - constant column list
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError("NOT_FOUND", "Document not found.", status_code=404)

    try:
        current = DocumentStatus(row["status"])
    except ValueError as exc:
        raise AppError(
            "INVALID_TRANSITION",
            f"Document has unknown status {row['status']!r}.",
            status_code=409,
        ) from exc
    assert_transition(current, DocumentStatus.RECEIVED)
    assert_guard(
        current,
        DocumentStatus.RECEIVED,
        TransitionContext(
            actor_id=actor_id,
            actor_type="USER",
            role=actor_role,
            manager_can_approve=manager_can_approve,
        ),
    )

    version = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "SELECT id FROM document_versions WHERE tenant_id = :t AND document_id = :d "
                "ORDER BY version_number DESC LIMIT 1"
            ),
            {"t": str(tenant_id), "d": str(document_id)},
        )
    ).first()
    if version is None:
        raise AppError(
            "DOCUMENT_INCOMPLETE", "Document has no uploaded version to reprocess.", status_code=409
        )

    await session.execute(  # type: ignore[attr-defined]
        text(
            "UPDATE processing_runs SET status = 'SUPERSEDED', updated_at = now() "
            "WHERE tenant_id = :t AND document_id = :d AND status IN ('QUEUED', 'RUNNING')"
        ),
        {"t": str(tenant_id), "d": str(document_id)},
    )

    bindings = structlog.contextvars.get_contextvars()
    correlation_id = bindings.get("correlation_id")
    run_id = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "INSERT INTO processing_runs "
                "(tenant_id, document_id, document_version_id, status, correlation_id) "
                "VALUES (:t, :d, :v, 'QUEUED', :corr) RETURNING id"
            ),
            {
                "t": str(tenant_id),
                "d": str(document_id),
                "v": str(version.id),
                "corr": correlation_id if isinstance(correlation_id, str) else None,
            },
        )
    ).scalar_one()

    updated = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"UPDATE documents SET status = 'RECEIVED', updated_at = now() "  # noqa: S608 - constant column list
                    f"WHERE tenant_id = :t AND id = :d RETURNING {DOCUMENT_COLUMNS}"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .one()
    )
    record = _document_dict(updated)

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="document.reprocess_requested",
        resource_type="document",
        resource_id=document_id,
        before={"status": current.value},
        after={"status": "RECEIVED", "run_id": str(run_id)},
    )
    await outbox.enqueue(
        session,
        tenant_id=tenant_id,
        aggregate_type="document",
        aggregate_id=document_id,
        event_type="document.reprocess_requested",
        payload={
            "document_id": str(document_id),
            "run_id": str(run_id),
            "client_id": str(record["client_id"]) if record["client_id"] else None,
            "sha256": record["sha256"],
            "status": "RECEIVED",
        },
    )
    await session.commit()  # type: ignore[attr-defined]
    logger.info(
        "document.reprocess_requested",
        tenant_id=str(tenant_id),
        document_id=str(document_id),
        run_id=str(run_id),
        previous_status=current.value,
    )
    return {"document": record, "run_id": run_id, "run_status": "QUEUED"}


VERSION_COLUMNS = "id, version_number, sha256, created_at, created_by"
RUN_COLUMNS = (
    "id, document_version_id, status, correlation_id, error_type, error_message, "
    "created_at, started_at, finished_at"
)


def _version_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "version_number": row["version_number"],
        "sha256": row["sha256"],
        "created_at": row["created_at"],
        "created_by": row["created_by"],
    }


def _run_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "document_version_id": row["document_version_id"],
        "status": row["status"],
        "correlation_id": row["correlation_id"],
        "error_type": row["error_type"],
        "error_message": row["error_message"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


async def list_documents(
    session: object,
    *,
    tenant_id: uuid.UUID,
    limit: int,
    cursor: str | None,
    client_id: uuid.UUID | None = None,
    status: str | None = None,
    document_type: str | None = None,
    received_from: Any = None,
    received_to: Any = None,
) -> tuple[list[dict[str, Any]], str | None]:
    from backend.application.pagination import clamp_limit, decode_cursor, encode_cursor
    from backend.application.services.document_states import DocumentStatus

    if status is not None:
        try:
            DocumentStatus(status)
        except ValueError as exc:
            raise AppError(
                "VALIDATION_ERROR", f"Unknown document status: {status}", status_code=422
            ) from exc

    size = clamp_limit(limit)
    sql = f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE tenant_id = :t"  # noqa: S608 - constant column list
    params: dict[str, Any] = {"t": str(tenant_id), "limit": size + 1}
    if client_id is not None:
        sql += " AND client_id = :client_id"
        params["client_id"] = str(client_id)
    if status is not None:
        sql += " AND status = :status"
        params["status"] = status
    if document_type is not None:
        sql += " AND document_type = :dtype"
        params["dtype"] = document_type
    if received_from is not None:
        sql += " AND received_at >= :rfrom"
        params["rfrom"] = received_from
    if received_to is not None:
        sql += " AND received_at <= :rto"
        params["rto"] = received_to
    if cursor:
        cursor_at, cursor_id = decode_cursor(cursor)
        sql += " AND (received_at, id) < (:cursor_at, :cursor_id)"
        params["cursor_at"] = cursor_at
        params["cursor_id"] = str(cursor_id)
    sql += " ORDER BY received_at DESC, id DESC LIMIT :limit"
    rows = (await session.execute(text(sql), params)).mappings().all()  # type: ignore[attr-defined]

    has_more = len(rows) > size
    page = rows[:size]
    items = [_document_dict(row) for row in page]
    next_cursor = (
        encode_cursor(page[-1]["received_at"], page[-1]["id"]) if has_more and page else None
    )
    return items, next_cursor


async def get_document_row(
    session: object, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> dict[str, Any]:
    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE tenant_id = :t AND id = :d"),  # noqa: S608 - constant column list
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError("NOT_FOUND", "Document not found.", status_code=404)
    return _document_dict(row)


async def list_versions(
    session: object, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> list[dict[str, Any]]:
    await get_document_row(session, tenant_id=tenant_id, document_id=document_id)
    rows = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {VERSION_COLUMNS} FROM document_versions "  # noqa: S608 - constant column list
                    "WHERE tenant_id = :t AND document_id = :d ORDER BY version_number"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .all()
    )
    return [_version_dict(row) for row in rows]


async def get_document_bundle(
    session: object, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> dict[str, Any]:
    document = await get_document_row(session, tenant_id=tenant_id, document_id=document_id)
    versions = await list_versions(session, tenant_id=tenant_id, document_id=document_id)
    run = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {RUN_COLUMNS} FROM processing_runs "  # noqa: S608 - constant column list
                    "WHERE tenant_id = :t AND document_id = :d "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .first()
    )
    return {
        **document,
        "versions": versions,
        "latest_run": _run_dict(run) if run is not None else None,
    }


async def get_storage_key(
    session: object, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> tuple[str, str, str]:
    """(storage_key, mime_type, original_filename) for an authorized download."""
    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    "SELECT storage_key, mime_type, original_filename FROM documents "
                    "WHERE tenant_id = :t AND id = :d"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError("NOT_FOUND", "Document not found.", status_code=404)
    return str(row["storage_key"]), str(row["mime_type"]), str(row["original_filename"])
