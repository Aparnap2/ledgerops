"""Immutable correction flow for evidenced extraction values (T-4.2).

A correction appends a ``document_corrections`` row (before/after JSONB)
and never mutates the extraction row. Revalidation replays every
correction recorded against the same extraction, in created order, over
the evidenced values, then runs the deterministic engine directly --
``run_validation`` cannot be reused because it always unwraps the stored
extraction -- while replicating its persistence steps (validation run,
one idempotent exception per issue, validation-completed audit) by
calling the same exported helpers.

Atomicity boundary: the WHOLE correction operation — ledger insert,
revalidation run, exception creation/auto-resolution, approval
invalidation, document status transition, idempotency completion and
all audit events — commits or rolls back as ONE database transaction.
Exception transitions participate via ``commit=False``; the final
document transition (or the explicit commit when the status does not
change) is the single commit point. A failure at any step rolls back
every effect, and a retry with the same idempotency key starts clean.

Version semantics: ``document_versions`` tracks uploaded SOURCE FILE
versions only (one per upload). A correction does NOT create a document
version; it appends an immutable ``document_corrections`` entry against
the source extraction. The effective corrected data is defined as the
source extraction with all of its corrections replayed in order — that
effective extraction is what revalidation runs on and what an approval
snapshot pins (with ``corrections_applied`` listing the ledger ids).
"""

import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import structlog
from contracts.extraction.models import (
    DocumentType,
    EvidencedInvoiceExtraction,
    InvoiceExtraction,
    Money,
)
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services import audit
from backend.application.services import idempotency as idem
from backend.application.services.audit import json_safe
from backend.application.services.document_transitions import transition_document
from backend.application.services.exceptions import (
    VALIDATION_RUN_COLUMNS,
    _as_date,
    _duplicate_candidates,
    _plain_extraction,
    create_exception,
    transition_exception,
)
from backend.domain.exceptions.state_machine import ExceptionStatus
from backend.domain.workflows.state_machine import DocumentStatus, TransitionContext
from backend.infrastructure.errors import AppError
from backend.validation.registry import ValidationContext
from backend.validation.rules import build_default_engine

logger = structlog.get_logger(__name__)

CORRECTABLE_FIELDS: tuple[str, ...] = (
    "supplier_name",
    "supplier_gstin",
    "buyer_name",
    "buyer_gstin",
    "invoice_number",
    "invoice_date",
    "due_date",
    "currency",
    "taxable_value",
    "cgst",
    "sgst",
    "igst",
    "grand_total",
)
STRING_FIELDS = frozenset(
    {"supplier_name", "supplier_gstin", "buyer_name", "buyer_gstin", "invoice_number"}
)
DATE_FIELDS = frozenset({"invoice_date", "due_date"})
MONEY_FIELDS = frozenset({"taxable_value", "cgst", "sgst", "igst", "grand_total"})
_CORRECTABLE = frozenset(CORRECTABLE_FIELDS)
_ALLOWED_STATUSES = frozenset({"VALIDATING", "REVIEW_REQUIRED", "APPROVED"})

CORRECTION_COLUMNS = (
    "id, tenant_id, document_id, extraction_id, field_name, before_value, "
    "after_value, created_by, created_at"
)


def _validation_error(message: str) -> AppError:
    return AppError("VALIDATION_ERROR", message, status_code=422)


def coerce_correction_value(field_name: str, value: Any) -> Any:
    """Coerce and validate one correction value into its JSONB-ready form.

    Pure and synchronous. Money fields take a ``Money`` object mapping
    (floats/bools rejected by the contracts ``StrictDecimal``) and return
    ``{"amount": str, "currency": ...}``; date fields take a canonical
    ISO ``YYYY-MM-DD`` string; string fields are stripped and must be
    non-blank and at most 255 characters (clearing a value is not
    supported in v1). ``currency`` additionally must be ``"INR"``, the
    only currency the extraction contracts allow. Every rejection is a
    422 ``VALIDATION_ERROR``.
    """
    if field_name not in _CORRECTABLE:
        raise _validation_error(
            f"Field {field_name!r} cannot be corrected. Allowed: {', '.join(CORRECTABLE_FIELDS)}."
        )
    if value is None:
        raise _validation_error(f"Correction value for {field_name!r} must not be null.")

    if field_name in MONEY_FIELDS:
        if isinstance(value, (bool, float)):
            raise _validation_error(
                f"Correction value for {field_name!r} must be a Money object "
                "with a decimal-string amount, not a float."
            )
        try:
            money = Money.model_validate(value)
        except ValidationError as exc:
            raise _validation_error(
                f"Correction value for {field_name!r} is not a valid Money object: {exc}"
            ) from exc
        return {"amount": str(money.amount), "currency": money.currency}

    if field_name in DATE_FIELDS:
        if not isinstance(value, str):
            raise _validation_error(
                f"Correction value for {field_name!r} must be an ISO date string."
            )
        text_value = value.strip()
        try:
            parsed = date.fromisoformat(text_value)
        except ValueError as exc:
            raise _validation_error(
                f"Correction value for {field_name!r} is not a valid ISO date: {text_value!r}."
            ) from exc
        if parsed.isoformat() != text_value:
            raise _validation_error(
                f"Correction value for {field_name!r} must be a canonical "
                f"YYYY-MM-DD date, not {text_value!r}."
            )
        return parsed.isoformat()

    # Remaining correctable fields are strings (``currency`` included).
    if not isinstance(value, str):
        raise _validation_error(f"Correction value for {field_name!r} must be a string.")
    stripped = value.strip()
    if not stripped:
        raise _validation_error(f"Correction value for {field_name!r} must not be blank.")
    if len(stripped) > 255:
        raise _validation_error(
            f"Correction value for {field_name!r} must be at most 255 characters."
        )
    if field_name == "currency" and stripped != "INR":
        raise _validation_error("Correction value for 'currency' must be 'INR'.")
    return stripped


def _serialize_value(value: Any) -> Any:
    """Serialize a typed plain-extraction value for JSONB storage."""
    if value is None:
        return None
    if isinstance(value, Money):
        return {"amount": str(value.amount), "currency": value.currency}
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return json_safe(value)


def _typed_value(field_name: str, json_value: Any) -> Any:
    """Materialize a stored JSONB correction value back to its typed form."""
    if field_name in MONEY_FIELDS:
        return Money.model_validate(json_value)
    if field_name in DATE_FIELDS:
        return date.fromisoformat(str(json_value))
    return str(json_value)


async def _supersede_approvals(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    document_id: uuid.UUID,
    correction_id: uuid.UUID,
) -> int:
    """Supersede active APPROVE rows if the approvals table (T-4.3) exists."""
    columns = (
        (
            await session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'approvals' "
                    "AND column_name IN ('tenant_id', 'document_id', 'decision', "
                    "'superseded_at')"
                )
            )
        )
        .scalars()
        .all()
    )
    if set(columns) != {"tenant_id", "document_id", "decision", "superseded_at"}:
        return 0
    result = await session.execute(
        text(
            "UPDATE approvals SET superseded_at = now() "
            "WHERE tenant_id = :t AND document_id = :d "
            "AND decision = 'APPROVE' AND superseded_at IS NULL"
        ),
        {"t": str(tenant_id), "d": str(document_id)},
    )
    count = int(getattr(result, "rowcount", 0) or 0)
    if count:
        await audit.record(
            session,
            tenant_id=tenant_id,
            actor_type="USER",
            actor_id=actor_id,
            action="document.approval_invalidated",
            resource_type="document",
            resource_id=document_id,
            after={
                "correction_id": str(correction_id),
                "superseded_count": count,
            },
        )
    return count


async def create_correction(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    actor_role: object,
    document_id: uuid.UUID,
    extraction_id: uuid.UUID,
    field_name: str,
    value: Any,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Append one immutable correction and revalidate the document.

    The extraction must be the latest SUCCEEDED extraction for the
    document (stale ids are a 409), the document must be VALIDATING,
    REVIEW_REQUIRED or APPROVED, and the value must coerce for the field
    type (422 otherwise). Revalidation replays all corrections for the
    extraction over the evidenced values, persists a validation run and
    exceptions, auto-resolves still-open exceptions whose code no longer
    fires (never dismissing), supersedes approvals when the approvals
    table exists, and drives the status: APPROVED always returns to
    REVIEW_REQUIRED, VALIDATING with issues moves to REVIEW_REQUIRED,
    and REVIEW_REQUIRED/VALIDATING-clean stay put (the state machine has
    no REVIEW_REQUIRED -> VALIDATING edge).
    """
    document_row = (
        (
            await session.execute(
                text(
                    "SELECT id, client_id, period_id, document_type, status, sha256, "
                    "received_at FROM documents "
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
    was_status = str(document["status"])
    if was_status not in _ALLOWED_STATUSES:
        raise AppError(
            "CORRECTION_NOT_ALLOWED",
            f"Documents in status {was_status} cannot be corrected.",
            status_code=409,
        )

    # An extraction that exists for another document is a mismatch (404);
    # any id that is not the latest SUCCEEDED extraction for this document
    # (including an unknown id) is stale (409).
    scoped_row = (
        (
            await session.execute(
                text("SELECT id, document_id FROM extractions WHERE tenant_id = :t AND id = :e"),
                {"t": str(tenant_id), "e": str(extraction_id)},
            )
        )
        .mappings()
        .first()
    )
    if scoped_row is not None and str(scoped_row["document_id"]) != str(document_id):
        raise AppError("NOT_FOUND", "Extraction not found.", status_code=404)

    latest_row = (
        (
            await session.execute(
                text(
                    "SELECT id, extracted_data FROM extractions "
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
    if latest_row is None or str(latest_row["id"]) != str(extraction_id):
        raise AppError(
            "STALE_EXTRACTION",
            "The extraction is not the latest succeeded extraction for this document.",
            status_code=409,
        )
    extraction = dict(latest_row)
    extracted_data = extraction["extracted_data"]

    after_value = coerce_correction_value(field_name, value)

    plain, evidenced = _plain_extraction(extracted_data)

    prior_rows = (
        (
            await session.execute(
                text(
                    "SELECT field_name, after_value FROM document_corrections "
                    "WHERE tenant_id = :t AND document_id = :d AND extraction_id = :e "
                    "ORDER BY created_at ASC, id ASC"
                ),
                {
                    "t": str(tenant_id),
                    "d": str(document_id),
                    "e": str(extraction_id),
                },
            )
        )
        .mappings()
        .all()
    )
    prior_corrections: list[tuple[str, Any]] = [
        (str(row["field_name"]), row["after_value"]) for row in prior_rows
    ]

    before_value: Any = None
    before_found = False
    for prior_field, prior_after in prior_corrections:
        if prior_field == field_name:
            before_value = prior_after
            before_found = True
    if not before_found:
        before_value = _serialize_value(getattr(plain, field_name))

    correction_row = (
        (
            await session.execute(
                text(
                    "INSERT INTO document_corrections "  # noqa: S608
                    "(tenant_id, document_id, extraction_id, field_name, "
                    " before_value, after_value, created_by) "
                    "VALUES (:t, :doc, :extraction, :field, "
                    " CAST(:before AS jsonb), CAST(:after AS jsonb), :actor) "
                    f"RETURNING {CORRECTION_COLUMNS}"
                ),
                {
                    "t": str(tenant_id),
                    "doc": str(document_id),
                    "extraction": str(extraction_id),
                    "field": field_name,
                    "before": json.dumps(json_safe(before_value)),
                    "after": json.dumps(json_safe(after_value)),
                    "actor": str(actor_id),
                },
            )
        )
        .mappings()
        .one()
    )
    correction = dict(correction_row)
    correction_id = uuid.UUID(str(correction["id"]))

    # Replay all corrections for this extraction (including the new one)
    # over the plain values and, when present, the evidenced copy --
    # corrected fields keep their original page/source_text but lose
    # confidence, marking them as manual values.
    corrected_plain: InvoiceExtraction = plain
    corrected_evidenced: EvidencedInvoiceExtraction | None = evidenced
    for corr_field, corr_after in [*prior_corrections, (field_name, after_value)]:
        typed = _typed_value(corr_field, corr_after)
        corrected_plain = corrected_plain.model_copy(update={corr_field: typed})
        if corrected_evidenced is not None:
            old_evidence: Any = getattr(corrected_evidenced, corr_field)
            new_evidence = old_evidence.model_copy(update={"value": typed, "confidence": None})
            corrected_evidenced = corrected_evidenced.model_copy(update={corr_field: new_evidence})

    # Revalidate directly over the corrected extraction, mirroring
    # run_validation's context construction and persistence steps.
    document_type: DocumentType | None = None
    if document["document_type"] is not None:
        try:
            document_type = DocumentType(str(document["document_type"]))
        except ValueError:
            document_type = None
    received_at = document["received_at"] if isinstance(document["received_at"], datetime) else None

    period_start: date | None = None
    period_end: date | None = None
    if document["period_id"] is not None:
        period_row = (
            (
                await session.execute(
                    text(
                        "SELECT period_start, period_end FROM accounting_periods "
                        "WHERE tenant_id = :t AND id = :p"
                    ),
                    {"t": str(tenant_id), "p": str(document["period_id"])},
                )
            )
            .mappings()
            .first()
        )
        if period_row is not None:
            period_start = _as_date(period_row["period_start"])
            period_end = _as_date(period_row["period_end"])

    candidates = await _duplicate_candidates(
        session, tenant_id=tenant_id, document=document, plain=corrected_plain
    )

    engine = build_default_engine()
    ctx = ValidationContext(
        extraction=corrected_plain,
        evidenced=corrected_evidenced,
        document_type=document_type,
        received_at=received_at,
        period_start=period_start,
        period_end=period_end,
        supplier_master=None,
        duplicate_candidates=candidates,
        has_supporting_document=False,
        require_supporting_document=False,
    )
    result = engine.run(ctx)

    result_label = "PASSED" if result.passed else "FAILED"
    ruleset_version = str(
        getattr(result, "ruleset_version", None)
        or getattr(engine, "ruleset_version", None)
        or "rules/v1"
    )
    run_row = (
        (
            await session.execute(
                text(
                    "INSERT INTO validation_runs "  # noqa: S608
                    "(tenant_id, document_id, extraction_id, rule_set_version, "
                    " result, results) "
                    "VALUES (:t, :doc, :extraction, :ruleset, :result, "
                    " CAST(:results AS jsonb)) "
                    f"RETURNING {VALIDATION_RUN_COLUMNS}"
                ),
                {
                    "t": str(tenant_id),
                    "doc": str(document_id),
                    "extraction": str(extraction_id),
                    "ruleset": ruleset_version,
                    "result": result_label,
                    "results": json.dumps(json_safe(result.model_dump(mode="json"))),
                },
            )
        )
        .mappings()
        .one()
    )
    validation_run_id = uuid.UUID(str(run_row["id"]))

    for issue in result.issues:
        await create_exception(
            session,
            tenant_id=tenant_id,
            document_id=document_id,
            extraction_id=extraction_id,
            validation_run_id=validation_run_id,
            issue=issue,
            actor_id=actor_id,
        )

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="document.validation_completed",
        resource_type="document",
        resource_id=document_id,
        after={
            "result": result_label,
            "ruleset_version": ruleset_version,
            "issue_count": len(result.issues),
        },
    )
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="document.corrected",
        resource_type="document",
        resource_id=document_id,
        after={
            "field_name": field_name,
            "before": before_value,
            "after": after_value,
            "correction_id": str(correction_id),
        },
    )

    # Auto-resolve still-active exceptions whose code no longer fires.
    # Resolution is a legitimate human-driven data fix (never a
    # dismissal); CRITICAL exceptions resolve exactly like the rest.
    new_codes = {issue.code for issue in result.issues}
    active_rows = (
        (
            await session.execute(
                text(
                    "SELECT id, code, status FROM exceptions "
                    "WHERE tenant_id = :t AND document_id = :d "
                    "AND extraction_id = :e "
                    "AND status IN ('OPEN', 'IN_PROGRESS', 'WAITING_FOR_CLIENT')"
                ),
                {
                    "t": str(tenant_id),
                    "d": str(document_id),
                    "e": str(extraction_id),
                },
            )
        )
        .mappings()
        .all()
    )
    for row in active_rows:
        if str(row["code"]) in new_codes:
            continue
        exception_id = uuid.UUID(str(row["id"]))
        note = f"Resolved by correction {correction_id}"
        if str(row["status"]) != ExceptionStatus.IN_PROGRESS.value:
            await transition_exception(
                session,
                tenant_id=tenant_id,
                actor_id=actor_id,
                exception_id=exception_id,
                target=ExceptionStatus.IN_PROGRESS,
                commit=False,
            )
        await transition_exception(
            session,
            tenant_id=tenant_id,
            actor_id=actor_id,
            exception_id=exception_id,
            target=ExceptionStatus.RESOLVED,
            note=note,
            commit=False,
        )

    await _supersede_approvals(
        session,
        tenant_id=tenant_id,
        actor_id=actor_id,
        document_id=document_id,
        correction_id=correction_id,
    )

    if idempotency_key:
        # Completed inside this transaction: the claim, correction,
        # revalidation, exceptions, invalidation, idempotency completion
        # and the status transition below commit or roll back together.
        await idem.complete(
            session,
            tenant_id=tenant_id,
            operation="document.correction",
            key=idempotency_key,
            status_code=201,
            body=correction,
        )

    target: DocumentStatus | None = None
    if was_status == DocumentStatus.APPROVED.value or (
        was_status == DocumentStatus.VALIDATING.value and result.issues
    ):
        target = DocumentStatus.REVIEW_REQUIRED

    if target is not None:
        await transition_document(
            session,
            tenant_id=tenant_id,
            actor=TransitionContext(actor_id=actor_id, actor_type="USER", role=actor_role),
            document_id=document_id,
            target=target,
        )
    else:
        await session.commit()

    logger.info(
        "document.corrected",
        tenant_id=str(tenant_id),
        document_id=str(document_id),
        extraction_id=str(extraction_id),
        correction_id=str(correction_id),
        field_name=field_name,
        was_status=was_status,
        result=result_label,
    )
    return correction
