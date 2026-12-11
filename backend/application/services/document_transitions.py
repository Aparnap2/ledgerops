"""Async document status transitions with audit in the same transaction.

The document row is locked FOR UPDATE, checked against the domain state
machine (assert_transition) and the human-only guards (assert_guard), then
updated and audited inside the caller's transaction, which is committed
before returning. A cross-tenant or absent document is indistinguishable
from a missing one (404), so existence never leaks across tenants.

SYSTEM actors skip the human guards for pipeline targets, but APPROVED and
EXPORTED remain human-only: assert_guard denies SYSTEM for those targets
regardless of any role attached to the context.
"""

import uuid
from typing import Any

import structlog
from sqlalchemy import text

from backend.application.services import audit
from backend.domain.workflows.state_machine import (
    DocumentStatus,
    TransitionContext,
    assert_guard,
    assert_transition,
)
from backend.infrastructure.errors import AppError

logger = structlog.get_logger(__name__)

# Local copy of the documents service column list (same pattern); defined
# here to avoid a circular import with backend.application.services.documents.
DOCUMENT_COLUMNS = (
    "id, client_id, period_id, document_type, status, original_filename, mime_type, "
    "sha256, file_size_bytes, received_at, source_channel, created_at, updated_at"
)


async def transition_document(
    session: object,
    *,
    tenant_id: uuid.UUID,
    actor: TransitionContext,
    document_id: uuid.UUID,
    target: DocumentStatus | str,
) -> dict[str, Any]:
    """Move one document to ``target`` status and audit before/after."""
    try:
        target_status = DocumentStatus(target)
    except ValueError as exc:
        raise AppError(
            "INVALID_TRANSITION",
            f"Unknown target document status {target!r}.",
            status_code=409,
        ) from exc

    row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {DOCUMENT_COLUMNS} FROM documents "  # noqa: S608 - constant column list
                    "WHERE tenant_id = :t AND id = :d FOR UPDATE"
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

    assert_transition(current, target_status)
    assert_guard(current, target_status, actor)

    updated = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    "UPDATE documents SET status = :status, updated_at = now() "  # noqa: S608
                    f"WHERE tenant_id = :t AND id = :d RETURNING {DOCUMENT_COLUMNS}"
                ),
                {
                    "status": target_status.value,
                    "t": str(tenant_id),
                    "d": str(document_id),
                },
            )
        )
        .mappings()
        .one()
    )

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type=actor.actor_type,
        actor_id=actor.actor_id,
        action="document.status_changed",
        resource_type="document",
        resource_id=document_id,
        before={"status": current.value},
        after={"status": target_status.value},
    )
    await session.commit()  # type: ignore[attr-defined]

    logger.info(
        "document.status_changed",
        tenant_id=str(tenant_id),
        document_id=str(document_id),
        actor_type=actor.actor_type,
        from_status=current.value,
        to_status=target_status.value,
    )
    return dict(updated)
