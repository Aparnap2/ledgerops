"""Exception lifecycle service and the validation runner (T-3.4).

``create_exception`` inserts into the caller's transaction (the caller
owns the commit) using ``ON CONFLICT ... DO NOTHING``, so a retried
validation never creates a duplicate exception for the same issue and a
RESOLVED/DISMISSED exception is returned untouched rather than silently
reopened. ``transition_exception`` and ``assign_exception`` lock the row,
check the domain state machine/guards, audit, and commit.
``run_validation`` loads the document/extraction, builds the plain
extraction plus a validation context, runs the deterministic engine,
persists the validation run and one exception per issue, audits, and --
when issues were found and the document is still VALIDATING -- moves it
to REVIEW_REQUIRED in the same transaction (the transition commits).

The validation engine itself is imported lazily: this module must import
and serve the exception lifecycle before (and after) the T-3.1/T-3.2
validation packages land, and tests inject a synthetic engine.
"""

import importlib
import inspect
import json
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol, cast

import structlog
from contracts.extraction.models import (
    DocumentType,
    EvidencedInvoiceExtraction,
    InvoiceExtraction,
    ValidationIssue,
    ValidationResult,
)
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services import audit
from backend.application.services.audit import json_safe
from backend.application.services.document_transitions import transition_document
from backend.domain.exceptions.state_machine import (
    ExceptionStatus,
    assert_transition,
    assert_transition_guard,
)
from backend.domain.workflows.state_machine import DocumentStatus, TransitionContext
from backend.infrastructure.errors import AppError

logger = structlog.get_logger(__name__)

EXCEPTION_COLUMNS = (
    "id, tenant_id, document_id, extraction_id, validation_run_id, code, severity, "
    "status, field, message, evidence, assignee_id, resolution_note, created_at, updated_at"
)
VALIDATION_RUN_COLUMNS = (
    "id, tenant_id, document_id, extraction_id, rule_set_version, result, results, created_at"
)


class _ValidationEngineLike(Protocol):
    """The engine surface ``run_validation`` needs (sync in T-3.1)."""

    def run(self, ctx: Any) -> ValidationResult:
        """Evaluate ``ctx`` and return the validation result."""
        ...


def _actor(actor_id: uuid.UUID | None) -> tuple[str, uuid.UUID | None]:
    """Audit actor for an optional user id: USER with an id, else SYSTEM."""
    if actor_id is None:
        return "SYSTEM", None
    return "USER", actor_id


def _coerce_status(value: object) -> ExceptionStatus | None:
    if isinstance(value, ExceptionStatus):
        return value
    try:
        return ExceptionStatus(str(value))
    except ValueError:
        return None


async def create_exception(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    extraction_id: uuid.UUID,
    validation_run_id: uuid.UUID,
    issue: ValidationIssue,
    actor_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Insert one exception idempotently; the caller owns the transaction.

    On conflict with ``uq_exceptions_document_code_extraction`` the
    existing row is selected and returned (even when RESOLVED/DISMISSED --
    never silently reopened), and no ``exception.created`` audit is
    written. The audit event is written only on an actual insert.
    """
    params: dict[str, Any] = {
        "t": str(tenant_id),
        "doc": str(document_id),
        "extraction": str(extraction_id),
        "run": str(validation_run_id),
        "code": issue.code,
        "severity": issue.severity,
        "field": issue.field,
        "message": issue.message,
        "evidence": json.dumps(json_safe(issue.evidence)),
    }
    row = (
        (
            await session.execute(
                text(
                    "INSERT INTO exceptions "  # noqa: S608
                    "(tenant_id, document_id, extraction_id, validation_run_id, code, "
                    " severity, status, field, message, evidence) "
                    "VALUES (:t, :doc, :extraction, :run, :code, :severity, 'OPEN', "
                    " :field, :message, CAST(:evidence AS jsonb)) "
                    "ON CONFLICT (tenant_id, document_id, code, extraction_id) "
                    "DO NOTHING "
                    f"RETURNING {EXCEPTION_COLUMNS}"
                ),
                params,
            )
        )
        .mappings()
        .first()
    )
    if row is not None:
        record = dict(row)
        actor_type, resolved_actor = _actor(actor_id)
        await audit.record(
            session,
            tenant_id=tenant_id,
            actor_type=actor_type,
            actor_id=resolved_actor,
            action="exception.created",
            resource_type="exception",
            resource_id=uuid.UUID(str(record["id"])),
            after={
                "status": record["status"],
                "code": record["code"],
                "severity": record["severity"],
                "field": record["field"],
            },
        )
        return record

    existing = (
        (
            await session.execute(
                text(
                    f"SELECT {EXCEPTION_COLUMNS} FROM exceptions "  # noqa: S608
                    "WHERE tenant_id = :t AND document_id = :doc AND code = :code "
                    "AND extraction_id = :extraction"
                ),
                {
                    "t": str(tenant_id),
                    "doc": str(document_id),
                    "code": issue.code,
                    "extraction": str(extraction_id),
                },
            )
        )
        .mappings()
        .first()
    )
    if existing is None:
        raise RuntimeError("exception disappeared after an insert conflict")
    return dict(existing)


async def _load_exception_for_update(
    session: AsyncSession, *, tenant_id: uuid.UUID, exception_id: uuid.UUID
) -> dict[str, Any]:
    row = (
        (
            await session.execute(
                text(
                    f"SELECT {EXCEPTION_COLUMNS} FROM exceptions "  # noqa: S608
                    "WHERE tenant_id = :t AND id = :exc FOR UPDATE"
                ),
                {"t": str(tenant_id), "exc": str(exception_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError("NOT_FOUND", "Exception not found.", status_code=404)
    return dict(row)


async def transition_exception(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    exception_id: uuid.UUID,
    target: ExceptionStatus | str,
    note: str | None = None,
    assignee_id: uuid.UUID | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Move one exception to ``target`` and audit before/after.

    Commits by default; pass ``commit=False`` to participate in the
    caller's transaction (the correction flow's atomic boundary).
    """
    target_status = _coerce_status(target)
    if target_status is None:
        raise AppError(
            "INVALID_TRANSITION",
            f"Unknown target exception status {target!r}.",
            status_code=409,
        )

    row = await _load_exception_for_update(session, tenant_id=tenant_id, exception_id=exception_id)
    current = _coerce_status(row["status"])
    if current is None:
        raise AppError(
            "INVALID_TRANSITION",
            f"Exception has unknown status {row['status']!r}.",
            status_code=409,
        )

    assert_transition(current, target_status)
    assert_transition_guard(current, target_status, severity=str(row["severity"]), note=note)

    # The note text is stored on the row only (never in the audit event);
    # it is persisted when resolving or dismissing, both of which require
    # one. Reopening keeps the previous resolution note as history.
    effective_note: Any = row["resolution_note"]
    if target_status in (ExceptionStatus.RESOLVED, ExceptionStatus.DISMISSED) and note is not None:
        effective_note = note
    effective_assignee: Any = row["assignee_id"]
    if assignee_id is not None:
        effective_assignee = assignee_id

    updated = (
        (
            await session.execute(
                text(
                    "UPDATE exceptions SET status = :status, updated_at = now(), "  # noqa: S608
                    "resolution_note = :note, assignee_id = :assignee "
                    f"WHERE tenant_id = :t AND id = :exc RETURNING {EXCEPTION_COLUMNS}"
                ),
                {
                    "status": target_status.value,
                    "note": effective_note,
                    "assignee": (
                        str(effective_assignee) if effective_assignee is not None else None
                    ),
                    "t": str(tenant_id),
                    "exc": str(exception_id),
                },
            )
        )
        .mappings()
        .one()
    )
    record = dict(updated)

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="exception.status_changed",
        resource_type="exception",
        resource_id=exception_id,
        before={"status": current.value},
        after={
            "status": target_status.value,
            "assignee_id": (
                str(record["assignee_id"]) if record["assignee_id"] is not None else None
            ),
        },
    )
    if commit:
        await session.commit()

    logger.info(
        "exception.status_changed",
        tenant_id=str(tenant_id),
        exception_id=str(exception_id),
        from_status=current.value,
        to_status=target_status.value,
    )
    return record


async def assign_exception(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    actor_id: uuid.UUID,
    exception_id: uuid.UUID,
    assignee_id: uuid.UUID,
) -> dict[str, Any]:
    """Assign an exception to an ACTIVE tenant member; audits and commits."""
    row = await _load_exception_for_update(session, tenant_id=tenant_id, exception_id=exception_id)

    member = (
        await session.execute(
            text(
                "SELECT id FROM memberships WHERE tenant_id = :t AND user_id = :u "
                "AND status = 'ACTIVE'"
            ),
            {"t": str(tenant_id), "u": str(assignee_id)},
        )
    ).first()
    if member is None:
        raise AppError(
            "ASSIGNEE_NOT_MEMBER",
            "Assignee is not an active member of this tenant.",
            status_code=422,
        )

    updated = (
        (
            await session.execute(
                text(
                    "UPDATE exceptions SET assignee_id = :assignee, updated_at = now() "  # noqa: S608
                    f"WHERE tenant_id = :t AND id = :exc RETURNING {EXCEPTION_COLUMNS}"
                ),
                {
                    "assignee": str(assignee_id),
                    "t": str(tenant_id),
                    "exc": str(exception_id),
                },
            )
        )
        .mappings()
        .one()
    )
    record = dict(updated)

    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="USER",
        actor_id=actor_id,
        action="exception.assigned",
        resource_type="exception",
        resource_id=exception_id,
        before={"assignee_id": str(row["assignee_id"]) if row["assignee_id"] is not None else None},
        after={"assignee_id": str(assignee_id)},
    )
    await session.commit()

    logger.info(
        "exception.assigned",
        tenant_id=str(tenant_id),
        exception_id=str(exception_id),
        assignee_id=str(assignee_id),
    )
    return record


def _plain_extraction(
    extracted_data: Any,
) -> tuple[InvoiceExtraction, EvidencedInvoiceExtraction | None]:
    """Unwrap evidenced ``extracted_data`` into a plain extraction."""
    if not isinstance(extracted_data, Mapping):
        return InvoiceExtraction(), None

    evidenced: EvidencedInvoiceExtraction | None = None
    try:
        evidenced = EvidencedInvoiceExtraction.model_validate(extracted_data)
    except ValidationError:
        evidenced = None
    if evidenced is not None:
        return (
            InvoiceExtraction(
                supplier_name=evidenced.supplier_name.value,
                supplier_gstin=evidenced.supplier_gstin.value,
                buyer_name=evidenced.buyer_name.value,
                buyer_gstin=evidenced.buyer_gstin.value,
                invoice_number=evidenced.invoice_number.value,
                invoice_date=evidenced.invoice_date.value,
                due_date=evidenced.due_date.value,
                currency=evidenced.currency.value or "INR",
                taxable_value=evidenced.taxable_value.value,
                cgst=evidenced.cgst.value,
                sgst=evidenced.sgst.value,
                igst=evidenced.igst.value,
                grand_total=evidenced.grand_total.value,
                lines=evidenced.lines,
            ),
            evidenced,
        )

    values: dict[str, Any] = {}
    for field_name in InvoiceExtraction.model_fields:
        if field_name == "lines":
            continue
        raw = extracted_data.get(field_name)
        value: Any = raw.get("value") if isinstance(raw, Mapping) and "value" in raw else raw
        if field_name == "currency":
            value = value or "INR"
        values[field_name] = value
    values["lines"] = extracted_data.get("lines") or []
    return InvoiceExtraction.model_validate(values), None


def _evidenced_value(extracted_data: Any, field_name: str) -> Any:
    """One evidenced field's ``.value`` (or the raw value when unwrapped)."""
    if not isinstance(extracted_data, Mapping):
        return None
    raw = extracted_data.get(field_name)
    if isinstance(raw, Mapping) and "value" in raw:
        return raw.get("value")
    return raw


def _as_str(value: Any) -> str | None:
    return str(value) if isinstance(value, str) and value != "" else None


def _as_date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _as_money_amount(value: Any) -> Decimal | None:
    candidate: Any = value
    if isinstance(value, Mapping):
        candidate = value.get("amount")
    elif hasattr(value, "amount"):
        candidate = value.amount
    if candidate is None or isinstance(candidate, bool):
        return None
    try:
        return Decimal(str(candidate))
    except (InvalidOperation, ValueError):
        return None


def _default_engine() -> _ValidationEngineLike:
    """Build the production engine lazily (T-3.1/T-3.2 integration point).

    ``build_default_engine`` lives in ``backend.validation.rules`` as
    landed (the task text placed it in ``backend.validation.engine``);
    probe both, then fall back to a manual ``register_all`` assembly.
    """
    for module_name in ("backend.validation.rules", "backend.validation.engine"):
        try:
            candidate_module = importlib.import_module(module_name)
        except ImportError:
            continue
        builder = getattr(candidate_module, "build_default_engine", None)
        if callable(builder):
            return cast(_ValidationEngineLike, builder())

    try:
        rules_module = importlib.import_module("backend.validation.rules")
        registry_module = importlib.import_module("backend.validation.registry")
        engine_module = importlib.import_module("backend.validation.engine")
    except ImportError as exc:
        raise RuntimeError(
            "validation engine is not available: backend.validation.engine / "
            "backend.validation.rules.register_all have not landed yet"
        ) from exc
    register_all = getattr(rules_module, "register_all", None)
    registry_cls = getattr(registry_module, "RuleRegistry", None)
    engine_cls = getattr(engine_module, "ValidationEngine", None)
    if not callable(register_all) or registry_cls is None or engine_cls is None:
        raise RuntimeError(
            "validation engine is not available: backend.validation.rules.register_all "
            "has not landed yet"
        )
    registry = registry_cls()
    register_all(registry)
    return cast(_ValidationEngineLike, engine_cls(registry))


async def _duplicate_candidates(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    document: Mapping[str, Any],
    plain: InvoiceExtraction,
) -> tuple[dict[str, Any], ...]:
    """Score other tenant documents via the T-3.3 duplicates module, if present."""
    try:
        duplicates_module = importlib.import_module("backend.validation.duplicates")
    except ImportError:
        return ()
    subject_cls = getattr(duplicates_module, "DuplicateSubject", None)
    find_candidates = getattr(duplicates_module, "find_duplicate_candidates", None)
    if subject_cls is None or not callable(find_candidates):
        return ()
    to_rule_evidence = getattr(duplicates_module, "to_rule_evidence", None)

    rows = (
        (
            await session.execute(
                text(
                    "SELECT d.id, d.client_id, d.sha256, e.extracted_data "
                    "FROM documents d "
                    "LEFT JOIN LATERAL ("
                    " SELECT ex.extracted_data FROM extractions ex "
                    " WHERE ex.tenant_id = d.tenant_id AND ex.document_id = d.id "
                    " ORDER BY ex.created_at DESC LIMIT 1"
                    ") e ON true "
                    "WHERE d.tenant_id = :t AND d.id <> :doc "
                    "ORDER BY d.received_at DESC LIMIT 200"
                ),
                {"t": str(tenant_id), "doc": str(document["id"])},
            )
        )
        .mappings()
        .all()
    )

    def subject_for(
        *,
        document_id: Any,
        client_id: Any,
        sha256: Any,
        supplier_name: Any,
        supplier_gstin: Any,
        invoice_number: Any,
        invoice_date: Any,
        grand_total_amount: Any,
    ) -> Any:
        return subject_cls(
            document_id=str(document_id),
            client_id=str(client_id) if client_id is not None else None,
            sha256=str(sha256) if sha256 is not None else None,
            supplier_name=_as_str(supplier_name),
            supplier_gstin=_as_str(supplier_gstin),
            invoice_number=_as_str(invoice_number),
            invoice_date=invoice_date,
            grand_total_amount=grand_total_amount,
        )

    existing_subjects = [
        subject_for(
            document_id=row["id"],
            client_id=row["client_id"],
            sha256=row["sha256"],
            supplier_name=_evidenced_value(row["extracted_data"], "supplier_name"),
            supplier_gstin=_evidenced_value(row["extracted_data"], "supplier_gstin"),
            invoice_number=_evidenced_value(row["extracted_data"], "invoice_number"),
            invoice_date=_as_date(_evidenced_value(row["extracted_data"], "invoice_date")),
            grand_total_amount=_as_money_amount(
                _evidenced_value(row["extracted_data"], "grand_total")
            ),
        )
        for row in rows
    ]
    query_subject = subject_for(
        document_id=document["id"],
        client_id=document["client_id"],
        sha256=document["sha256"],
        supplier_name=plain.supplier_name,
        supplier_gstin=plain.supplier_gstin,
        invoice_number=plain.invoice_number,
        invoice_date=plain.invoice_date,
        grand_total_amount=plain.grand_total.amount if plain.grand_total is not None else None,
    )

    raw_candidates = find_candidates(query_subject, existing_subjects)
    normalized: list[dict[str, Any]] = []
    for candidate in raw_candidates:
        if isinstance(candidate, Mapping):
            normalized.append(dict(candidate))
        elif callable(to_rule_evidence):
            normalized.append(dict(to_rule_evidence(candidate)))
        elif hasattr(candidate, "model_dump"):
            normalized.append(dict(candidate.model_dump(mode="json")))
        else:
            normalized.append(
                {
                    "document_id": str(getattr(candidate, "document_id", "")),
                    "score": str(getattr(candidate, "score", "")),
                    "matched_fields": list(getattr(candidate, "matched_fields", ())),
                }
            )
    return tuple(normalized)


async def run_validation(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    extraction_id: uuid.UUID,
    actor_id: uuid.UUID | None = None,
    engine: _ValidationEngineLike | None = None,
) -> ValidationResult:
    """Run deterministic validation for one extraction and persist outcomes.

    Persists the ``validation_runs`` row, one exception per issue
    (idempotently), and the ``document.validation_completed`` audit. When
    issues were found and the document is still VALIDATING, it moves to
    REVIEW_REQUIRED; that transition commits the whole transaction. With
    no issues the run/exceptions/audit commit alone and the document
    stays VALIDATING. Re-running on an already REVIEW_REQUIRED document
    persists the new run without re-driving the transition.
    """
    document_row = (
        (
            await session.execute(
                text(
                    "SELECT id, client_id, period_id, document_type, status, sha256, "
                    "received_at FROM documents WHERE tenant_id = :t AND id = :d"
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

    extraction_row = (
        (
            await session.execute(
                text(
                    "SELECT id, tenant_id, document_id, extracted_data FROM extractions "
                    "WHERE tenant_id = :t AND id = :e AND document_id = :d"
                ),
                {
                    "t": str(tenant_id),
                    "e": str(extraction_id),
                    "d": str(document_id),
                },
            )
        )
        .mappings()
        .first()
    )
    if extraction_row is None:
        raise AppError("NOT_FOUND", "Extraction not found.", status_code=404)
    extracted_data = extraction_row["extracted_data"]

    plain, evidenced = _plain_extraction(extracted_data)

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

    # VAL-005 compares against a configured supplier master. No supplier
    # registry exists yet, so no master is passed and the rule skips. (The
    # document's client is the buyer, not the supplier — never use it here.)
    supplier_master: Any = None

    candidates = await _duplicate_candidates(
        session, tenant_id=tenant_id, document=document, plain=plain
    )

    resolved_engine = engine if engine is not None else _default_engine()

    try:
        registry_module_for_ctx = importlib.import_module("backend.validation.registry")
        context_cls = getattr(registry_module_for_ctx, "ValidationContext", None)
    except ImportError as exc:
        raise RuntimeError(
            "validation context is not available: backend.validation.registry has not landed yet"
        ) from exc
    if context_cls is None:
        raise RuntimeError("backend.validation.registry has no ValidationContext")

    potential_kwargs: dict[str, Any] = {
        "extraction": plain,
        "evidenced": evidenced,
        "document_type": document_type,
        "received_at": received_at,
        "period_start": period_start,
        "period_end": period_end,
        "supplier_master": supplier_master,
        "duplicate_candidates": candidates,
        "has_supporting_document": False,
        "require_supporting_document": False,
    }
    try:
        accepted = set(inspect.signature(context_cls).parameters)
    except (TypeError, ValueError):
        accepted = set(potential_kwargs)
    ctx_kwargs = {name: value for name, value in potential_kwargs.items() if name in accepted}
    ctx = context_cls(**ctx_kwargs)

    maybe_result: Any = resolved_engine.run(ctx)
    result: ValidationResult
    if inspect.isawaitable(maybe_result):
        result = cast(ValidationResult, await maybe_result)
    else:
        result = cast(ValidationResult, maybe_result)

    result_label = "PASSED" if result.passed else "FAILED"
    ruleset_version = str(
        getattr(result, "ruleset_version", None)
        or getattr(resolved_engine, "ruleset_version", None)
        or "rules/v1"
    )
    run_row = (
        (
            await session.execute(
                text(
                    "INSERT INTO validation_runs "  # noqa: S608
                    "(tenant_id, document_id, extraction_id, rule_set_version, result, results) "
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

    actor_type, resolved_actor = _actor(actor_id)
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type=actor_type,
        actor_id=resolved_actor,
        action="document.validation_completed",
        resource_type="document",
        resource_id=document_id,
        after={
            "result": result_label,
            "ruleset_version": ruleset_version,
            "issue_count": len(result.issues),
        },
    )

    if result.issues and str(document["status"]) == DocumentStatus.VALIDATING.value:
        # Commits the run row, exceptions, audits and this transition.
        await transition_document(
            session,
            tenant_id=tenant_id,
            actor=TransitionContext(actor_id=None, actor_type="SYSTEM", role=None),
            document_id=document_id,
            target=DocumentStatus.REVIEW_REQUIRED,
        )
    else:
        await session.commit()

    logger.info(
        "document.validation_completed",
        tenant_id=str(tenant_id),
        document_id=str(document_id),
        extraction_id=str(extraction_id),
        validation_run_id=str(validation_run_id),
        result=result_label,
        issue_count=len(result.issues),
    )
    return result
