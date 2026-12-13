"""Human approval decisions (T-4.3).

The approval row, the explicit ``document.<decision>`` audit event and the
document status transition all land in the caller's transaction: the row
is inserted first, then ``transition_document`` re-locks the document,
state-checks and guards the move, writes its own ``status_changed``
audit and commits everything. A failed transition therefore rolls the
approval row back with it -- an approval can never survive a move the
state machine rejects.

APPROVE snapshots the evidenced extraction (plus the latest document
version, validation run and applied corrections) into ``approved_data``
so the approved numbers stay exactly what the reviewer saw, even if the
extraction is later superseded. REJECT and RETURN store a null snapshot.
Corrections live in ``document_corrections`` (T-4.2, migration 0020),
which may not exist yet when this runs in isolation, so their presence
is probed via ``information_schema`` and an absent table snapshots as an
empty list (the same pattern as the review bundle in T-4.1).
"""

import hashlib
import json
import uuid
from typing import Any

import structlog
from sqlalchemy import text

from backend.application.policies.roles import Permission, has_permission
from backend.application.services import audit
from backend.application.services.document_transitions import transition_document
from backend.application.services.documents import DOCUMENT_COLUMNS
from backend.domain.workflows.state_machine import DocumentStatus, TransitionContext
from backend.infrastructure.errors import AppError

logger = structlog.get_logger(__name__)

APPROVAL_COLUMNS = (
    "id, document_id, reviewer_id, decision, comments, approved_data, "
    "extraction_id, validation_run_id, superseded_at, created_at"
)
_EXTRACTION_COLUMNS = "id, document_version_id, extracted_data"
_VALIDATION_COLUMNS = "id, rule_set_version, result, results"

DECISIONS = frozenset({"APPROVE", "REJECT", "RETURN"})
_TARGET_BY_DECISION: dict[str, DocumentStatus] = {
    "APPROVE": DocumentStatus.APPROVED,
    "REJECT": DocumentStatus.REJECTED,
    "RETURN": DocumentStatus.REVIEW_REQUIRED,
}
_BLOCKING_SEVERITIES = frozenset({"HIGH", "CRITICAL"})


def _snapshot_hash(snapshot: dict[str, Any]) -> str:
    """Canonical-JSON sha256 of an approval snapshot (audit fingerprint)."""
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _load_corrections_applied(
    session: object, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Corrections applied to the document (id/field/after), or [] pre-T-4.2.

    Existence is probed via ``information_schema`` once per approval so
    the snapshot works unchanged before migration 0020 is applied (empty
    list) and after it (real correction ids, oldest first).
    """
    exists = (
        await session.execute(  # type: ignore[attr-defined]
            text(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = current_schema() AND table_name = 'document_corrections' "
                "LIMIT 1"
            )
        )
    ).first()
    if exists is None:
        return []
    rows = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    "SELECT id, field_name, after_value FROM document_corrections "
                    "WHERE tenant_id = :t AND document_id = :d "
                    "ORDER BY created_at ASC, id ASC"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .all()
    )
    return [dict(row) for row in rows]


def _effective_extraction(extracted_data: Any, corrections: list[dict[str, Any]]) -> Any:
    """Apply corrections to evidenced extraction values (deep copy).

    Corrected fields keep their page/source_text evidence but lose the
    extractor confidence (None = manually corrected, distinguishable from
    machine-extracted values). Corrections whose field is absent from the
    extraction are added as bare evidenced values.
    """
    import copy

    effective = copy.deepcopy(extracted_data)
    if not isinstance(effective, dict):
        return effective
    for correction in corrections:
        field_name = str(correction["field_name"])
        after = correction["after_value"]
        current = effective.get(field_name)
        if isinstance(current, dict) and "value" in current:
            current["value"] = after
            current["confidence"] = None
        else:
            effective[field_name] = {"value": after, "confidence": None, "page": None}
    return effective


def _blocking_codes(exception_codes: list[str], validation_run: dict[str, Any] | None) -> list[str]:
    """Deduplicated blocking codes from open exceptions + a failed run."""
    codes = list(exception_codes)
    if validation_run is not None and str(validation_run["result"]) == "FAILED":
        results = validation_run["results"]
        issues = results.get("issues") if isinstance(results, dict) else None
        if isinstance(issues, list):
            for issue in issues:
                if not isinstance(issue, dict):
                    continue
                if str(issue.get("severity")) in _BLOCKING_SEVERITIES:
                    code = issue.get("code")
                    if isinstance(code, str) and code:
                        codes.append(code)
    return list(dict.fromkeys(codes))


async def create_approval(
    session: object,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    actor_role: object,
    manager_can_approve: bool,
    document_id: uuid.UUID,
    decision: str,
    comments: str | None,
    expected_extraction_id: uuid.UUID,
) -> tuple[dict[str, Any], int]:
    """Record one human decision and drive the document status with it.

    Returns ``(approval_row, 201)``. Raises ``AppError`` with the public
    codes: 404 NOT_FOUND (unknown/cross-tenant document), 409
    STALE_VERSION (no succeeded extraction, or it is not the one the
    reviewer saw), 403 FORBIDDEN (role lacks APPROVE_DOCUMENTS), 422
    VALIDATION_ERROR (REJECT/RETURN without comments), 409
    APPROVAL_BLOCKED (APPROVE with open HIGH/CRITICAL exceptions or a
    FAILED latest validation run carrying HIGH/CRITICAL issues), plus
    whatever ``transition_document`` raises for an illegal move.
    """
    if decision not in DECISIONS:
        raise AppError(
            "VALIDATION_ERROR",
            f"Unknown approval decision: {decision}.",
            status_code=422,
        )
    normalized_comments = comments.strip() if comments and comments.strip() else None

    document_row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {DOCUMENT_COLUMNS} FROM documents "  # noqa: S608
                    "WHERE tenant_id = :t AND id = :d FOR UPDATE"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .first()
    )
    if document_row is None:
        raise AppError("NOT_FOUND", "Document not found.", status_code=404)
    document = dict(document_row)
    status_before = str(document["status"])

    extraction_row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {_EXTRACTION_COLUMNS} FROM extractions "  # noqa: S608
                    "WHERE tenant_id = :t AND document_id = :d "
                    "AND processing_status = 'SUCCEEDED' "
                    "ORDER BY created_at DESC, id DESC LIMIT 1"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .first()
    )
    if extraction_row is None or uuid.UUID(str(extraction_row["id"])) != expected_extraction_id:
        raise AppError(
            "STALE_VERSION",
            "The extraction you reviewed is no longer the latest succeeded extraction.",
            status_code=409,
        )
    extraction = dict(extraction_row)
    extraction_id = uuid.UUID(str(extraction["id"]))

    if not has_permission(
        actor_role, Permission.APPROVE_DOCUMENTS, manager_can_approve=manager_can_approve
    ):
        raise AppError(
            "FORBIDDEN",
            "Your role does not allow approving, rejecting or returning documents.",
            status_code=403,
        )
    if decision in ("REJECT", "RETURN") and normalized_comments is None:
        raise AppError(
            "VALIDATION_ERROR",
            f"A {decision.lower()} decision requires comments explaining why.",
            status_code=422,
        )

    validation_row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"SELECT {_VALIDATION_COLUMNS} FROM validation_runs "  # noqa: S608
                    "WHERE tenant_id = :t AND document_id = :d "
                    "ORDER BY created_at DESC, id DESC LIMIT 1"
                ),
                {"t": str(tenant_id), "d": str(document_id)},
            )
        )
        .mappings()
        .first()
    )
    validation_run = dict(validation_row) if validation_row is not None else None
    validation_run_id = uuid.UUID(str(validation_run["id"])) if validation_run is not None else None

    approved_data: dict[str, Any] | None = None
    if decision == "APPROVE":
        exception_rows = (
            (
                await session.execute(  # type: ignore[attr-defined]
                    text(
                        "SELECT code FROM exceptions "
                        "WHERE tenant_id = :t AND document_id = :d "
                        "AND status IN ('OPEN', 'IN_PROGRESS', 'WAITING_FOR_CLIENT') "
                        "AND severity IN ('HIGH', 'CRITICAL') "
                        "ORDER BY created_at ASC, id ASC"
                    ),
                    {"t": str(tenant_id), "d": str(document_id)},
                )
            )
            .mappings()
            .all()
        )
        blocking = _blocking_codes([str(row["code"]) for row in exception_rows], validation_run)
        if blocking:
            raise AppError(
                "APPROVAL_BLOCKED",
                "Open high-severity exceptions or a failed validation run block approval.",
                status_code=409,
                details={"codes": blocking},
            )

        version_row = (
            (
                await session.execute(  # type: ignore[attr-defined]
                    text(
                        "SELECT id FROM document_versions "
                        "WHERE tenant_id = :t AND document_id = :d "
                        "ORDER BY version_number DESC LIMIT 1"
                    ),
                    {"t": str(tenant_id), "d": str(document_id)},
                )
            )
            .mappings()
            .first()
        )
        version_id = (
            uuid.UUID(str(version_row["id"]))
            if version_row is not None
            else uuid.UUID(str(extraction["document_version_id"]))
        )
        approved_data = {
            "extraction_id": str(extraction_id),
            "document_version_id": str(version_id),
            "validation_run_id": str(validation_run_id) if validation_run_id else None,
            "ruleset_version": (
                str(validation_run["rule_set_version"]) if validation_run is not None else None
            ),
            "extraction": _effective_extraction(
                extraction["extracted_data"],
                await _load_corrections_applied(
                    session, tenant_id=tenant_id, document_id=document_id
                ),
            ),
            "corrections_applied": [
                str(c["id"])
                for c in await _load_corrections_applied(
                    session, tenant_id=tenant_id, document_id=document_id
                )
            ],
            "document": {
                "id": str(document["id"]),
                "client_id": str(document["client_id"])
                if document["client_id"] is not None
                else None,
                "status_before": status_before,
            },
        }

    approval_row = (
        (
            await session.execute(  # type: ignore[attr-defined]
                text(
                    f"INSERT INTO approvals "  # noqa: S608 - constant column list
                    "(tenant_id, document_id, reviewer_id, decision, comments, "
                    " approved_data, extraction_id, validation_run_id) "
                    "VALUES (:t, :doc, :reviewer, :decision, :comments, "
                    " CAST(:approved_data AS jsonb), :extraction, :validation_run) "
                    f"RETURNING {APPROVAL_COLUMNS}"
                ),
                {
                    "t": str(tenant_id),
                    "doc": str(document_id),
                    "reviewer": str(actor_id),
                    "decision": decision,
                    "comments": normalized_comments,
                    "approved_data": (
                        json.dumps(approved_data, default=str)
                        if approved_data is not None
                        else None
                    ),
                    "extraction": str(extraction_id),
                    "validation_run": str(validation_run_id) if validation_run_id else None,
                },
            )
        )
        .mappings()
        .one()
    )
    approval = dict(approval_row)

    audit_after: dict[str, Any] = {
        "approval_id": str(approval["id"]),
        "decision": decision,
        "extraction_id": str(extraction_id),
    }
    if approved_data is not None:
        audit_after["snapshot_hash"] = _snapshot_hash(approved_data)
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action=f"document.{decision.lower()}",
        resource_type="document",
        resource_id=document_id,
        after=audit_after,
    )

    # Commits the approval row and both audit events with the transition.
    await transition_document(
        session,
        tenant_id=tenant_id,
        actor=TransitionContext(
            actor_id=actor_id,
            actor_type="USER",
            role=actor_role,
            manager_can_approve=manager_can_approve,
        ),
        document_id=document_id,
        target=_TARGET_BY_DECISION[decision],
    )

    logger.info(
        "document.approval_recorded",
        tenant_id=str(tenant_id),
        document_id=str(document_id),
        approval_id=str(approval["id"]),
        decision=decision,
        from_status=status_before,
        to_status=_TARGET_BY_DECISION[decision].value,
    )
    return approval, 201
