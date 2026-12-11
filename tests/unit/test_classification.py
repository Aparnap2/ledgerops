"""Classification outcome matrix (T-2.7): hand-written expectations."""

from decimal import Decimal

import pytest
from contracts.extraction.models import DocumentType

from backend.domain.documents.classification import (
    AUTO_PROCESSABLE_TYPES,
    CONFIDENCE_THRESHOLD,
    classify_outcome,
)
from backend.infrastructure.ai.protocols import ClassificationResult

pytestmark = pytest.mark.unit

# Hand-written, never derived from the implementation constants.
EXPECTED_AUTO_PROCESSABLE = frozenset(
    {
        DocumentType.PURCHASE_INVOICE,
        DocumentType.SALES_INVOICE,
        DocumentType.CREDIT_NOTE,
        DocumentType.DEBIT_NOTE,
        DocumentType.RECEIPT,
    }
)
EXPECTED_UNSUPPORTED = frozenset(
    {
        DocumentType.BANK_STATEMENT,
        DocumentType.OTHER,
        DocumentType.UNKNOWN,
    }
)

ABOVE_THRESHOLD = Decimal("0.95")
BELOW_THRESHOLD = Decimal("0.50")


def test_auto_processable_types_are_exactly_the_five_invoice_like_types() -> None:
    assert AUTO_PROCESSABLE_TYPES == EXPECTED_AUTO_PROCESSABLE
    assert EXPECTED_AUTO_PROCESSABLE.isdisjoint(EXPECTED_UNSUPPORTED)
    assert frozenset(DocumentType) == EXPECTED_AUTO_PROCESSABLE | EXPECTED_UNSUPPORTED


def test_confidence_threshold_is_080() -> None:
    assert Decimal("0.80") == CONFIDENCE_THRESHOLD


@pytest.mark.parametrize("document_type", sorted(DocumentType, key=lambda t: t.value))
@pytest.mark.parametrize(
    ("confidence", "above"),
    [(ABOVE_THRESHOLD, True), (BELOW_THRESHOLD, False)],
)
def test_outcome_matrix(document_type: DocumentType, confidence: Decimal, above: bool) -> None:
    if document_type in EXPECTED_UNSUPPORTED:
        expected = "UNSUPPORTED"
    elif above:
        expected = "CLASSIFIED"
    else:
        expected = "REVIEW_REQUIRED"
    result = ClassificationResult(document_type, confidence)
    assert classify_outcome(result) == expected


@pytest.mark.parametrize("document_type", sorted(EXPECTED_AUTO_PROCESSABLE, key=lambda t: t.value))
def test_boundary_confidence_exactly_threshold_is_classified(
    document_type: DocumentType,
) -> None:
    result = ClassificationResult(document_type, Decimal("0.80"))
    assert classify_outcome(result) == "CLASSIFIED"


@pytest.mark.parametrize("document_type", sorted(EXPECTED_AUTO_PROCESSABLE, key=lambda t: t.value))
def test_just_below_threshold_is_review_required(document_type: DocumentType) -> None:
    result = ClassificationResult(document_type, Decimal("0.7999"))
    assert classify_outcome(result) == "REVIEW_REQUIRED"


@pytest.mark.parametrize("document_type", sorted(EXPECTED_UNSUPPORTED, key=lambda t: t.value))
@pytest.mark.parametrize("confidence", [Decimal("1.0"), Decimal("0.80"), Decimal("0.50")])
def test_unsupported_types_are_unsupported_at_any_confidence(
    document_type: DocumentType, confidence: Decimal
) -> None:
    result = ClassificationResult(document_type, confidence)
    assert classify_outcome(result) == "UNSUPPORTED"


def test_unknown_is_unsupported_even_at_full_confidence() -> None:
    result = ClassificationResult(DocumentType.UNKNOWN, Decimal("1.0"))
    assert classify_outcome(result) == "UNSUPPORTED"
