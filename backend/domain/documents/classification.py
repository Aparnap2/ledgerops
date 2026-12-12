"""Classification result handling (T-2.7).

A provider classification is persisted as one ``classifications`` row per
processing run, together with the outcome that decides whether the worker
may auto-process the document:

* ``CLASSIFIED`` — an auto-processable type at or above the confidence
  threshold; the worker sets ``document_type`` and proceeds to extraction.
* ``REVIEW_REQUIRED`` — an auto-processable type below the threshold; the
  document is parked for human review and ``document_type`` stays NULL
  (never guess/write the low-confidence value onto the document).
* ``UNSUPPORTED`` — a type outside the auto-processable set (including
  ``UNKNOWN``, ``OTHER`` and ``BANK_STATEMENT``); also parked in
  ``REVIEW_REQUIRED`` at the document level.

The caller owns the transaction/commit: :func:`apply_classification`
inserts the classification row (and, for non-CLASSIFIED outcomes, the audit
event) into the caller's session so they commit or roll back together with
the document-type update and status transition.
"""

import uuid
from decimal import Decimal

from contracts.extraction.models import DocumentType
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services import audit
from backend.infrastructure.ai.protocols import ClassificationResult

__all__ = [
    "AUTO_PROCESSABLE_TYPES",
    "CONFIDENCE_THRESHOLD",
    "apply_classification",
    "classify_outcome",
]

AUTO_PROCESSABLE_TYPES: frozenset[DocumentType] = frozenset(
    {
        DocumentType.PURCHASE_INVOICE,
        DocumentType.SALES_INVOICE,
        DocumentType.CREDIT_NOTE,
        DocumentType.DEBIT_NOTE,
        DocumentType.RECEIPT,
    }
)
"""Document types the pipeline may process without human classification review."""

CONFIDENCE_THRESHOLD: Decimal = Decimal("0.80")
"""Minimum classification confidence required for auto-processing."""


def classify_outcome(result: ClassificationResult) -> str:
    """Map a classification result to CLASSIFIED/REVIEW_REQUIRED/UNSUPPORTED.

    Unsupported types (including ``UNKNOWN``) are never auto-processable,
    however confident the provider claims to be; an auto-processable type
    below :data:`CONFIDENCE_THRESHOLD` needs human review.
    """
    if result.document_type not in AUTO_PROCESSABLE_TYPES:
        return "UNSUPPORTED"
    if result.confidence < CONFIDENCE_THRESHOLD:
        return "REVIEW_REQUIRED"
    return "CLASSIFIED"


async def apply_classification(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    run_id: uuid.UUID,
    result: ClassificationResult,
    actor_id: uuid.UUID | None = None,
) -> str:
    """Persist one classification row in the caller's transaction.

    ``document_type`` is stored as NULL for ``UNKNOWN`` (never guessed) and
    as the provider's type string otherwise; ``confidence`` is stored as
    ``str(result.confidence)``. For ``REVIEW_REQUIRED``/``UNSUPPORTED``
    outcomes an audit event is recorded in the same transaction. The caller
    owns the commit (the processing task's transition commits).
    """
    outcome = classify_outcome(result)
    document_type: str | None = (
        None if result.document_type is DocumentType.UNKNOWN else result.document_type.value
    )
    confidence = str(result.confidence)
    await session.execute(
        text(
            "INSERT INTO classifications "
            "(tenant_id, document_id, run_id, document_type, confidence, outcome) "
            "VALUES (:t, :doc, :run, :dtype, :confidence, :outcome)"
        ),
        {
            "t": str(tenant_id),
            "doc": str(document_id),
            "run": str(run_id),
            "dtype": document_type,
            "confidence": confidence,
            "outcome": outcome,
        },
    )
    if outcome == "REVIEW_REQUIRED":
        action = "document.classification_review_required"
    elif outcome == "UNSUPPORTED":
        action = "document.unsupported"
    else:
        return outcome
    await audit.record(
        session,
        tenant_id=tenant_id,
        actor_type="SYSTEM" if actor_id is None else "USER",
        actor_id=actor_id,
        action=action,
        resource_type="document",
        resource_id=document_id,
        after={
            "document_type": document_type,
            "confidence": confidence,
            "outcome": outcome,
        },
    )
    return outcome
