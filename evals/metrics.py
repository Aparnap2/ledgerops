"""Pure scoring functions for the evaluation harness (T-2.6).

Definitions (mirrored in ``evals/README.md``):

* Field comparison is exact on the *value* only (``FieldEvidence.value``),
  canonicalised: ``Decimal``/``Money`` amounts compare numerically
  (``118.00`` == ``118.0``), ``Money`` also compares currency, dates compare
  by ISO form, strings compare byte-for-byte.
* A field counts toward a case's per-field total when it is *present* in
  the expected extraction or in the predicted extraction (value is not
  ``None`` on either side). Both-absent fields are not scored, so trivial
  ``None``/``None`` agreements do not inflate accuracy.
* A ``None`` prediction (no fixture, malformed fixture, ...) is scored as
  the empty evidenced extraction (every value ``None``, currency ``INR``
  per the contract default, no lines): present expected fields then fail,
  while classification is scored separately via ``predicted_type``.
* Classification: ``false_positive`` = expected type outside the
  invoice family but predicted inside it; ``missed`` = expected inside
  the invoice family but predicted outside it (``UNKNOWN``/unsupported).
  A wrong-but-in-family prediction (e.g. SALES vs PURCHASE) is simply
  incorrect, neither a false positive nor a missed case.
* Evidence coverage: over expected fields that carry both a value and a
  page (gold asserts provenance for them), the fraction whose predicted
  evidence also has a page. ``None`` when no such field exists.
* GSTIN validity: fraction of cases predicting a ``supplier_gstin`` whose
  value matches the Indian GSTIN pattern; ``None`` when no case predicts
  one.
* Line items: totals are counts of expected/predicted lines; an exact
  match is a positionally equal ``InvoiceLine`` (Pydantic equality).
"""

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from contracts.extraction.models import (
    DocumentType,
    EvidencedInvoiceExtraction,
    FieldEvidence,
    Money,
)

from evals.dataset import GoldCase

__all__ = [
    "FIELD_NAMES",
    "GSTIN_PATTERN",
    "INVOICE_FAMILY_TYPES",
    "CaseResult",
    "aggregate",
    "compare_field",
    "is_valid_gstin",
    "score_case",
]

FIELD_NAMES: tuple[str, ...] = tuple(
    name for name in EvidencedInvoiceExtraction.model_fields if name != "lines"
)
"""Scored evidenced field names (every ``EvidencedInvoiceExtraction`` facet except ``lines``)."""

INVOICE_FAMILY_TYPES: frozenset[DocumentType] = frozenset(
    {
        DocumentType.PURCHASE_INVOICE,
        DocumentType.SALES_INVOICE,
        DocumentType.CREDIT_NOTE,
        DocumentType.DEBIT_NOTE,
        DocumentType.RECEIPT,
    }
)
"""Invoice-like document types (mirrors the backend auto-processable set)."""

GSTIN_PATTERN: re.Pattern[str] = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
"""Indian GSTIN shape: 2 digits, 5 letters, 4 digits, letter, [1-9A-Z], 'Z', alphanumeric."""


def is_valid_gstin(value: str) -> bool:
    """Return True when ``value`` matches the Indian GSTIN pattern."""
    return GSTIN_PATTERN.match(value) is not None


def _decimal_canonical(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _canonical_value(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, Money):
        return f"{_decimal_canonical(value.amount)}|{value.currency}"
    if isinstance(value, Decimal):
        return _decimal_canonical(value)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def compare_field(
    expected_evidence: FieldEvidence[Any] | None,
    predicted_evidence: FieldEvidence[Any] | None,
) -> bool:
    """Exact value match between two field evidences (``None``-safe).

    A missing evidence envelope is treated as an envelope with value
    ``None``, so ``compare_field(None, None)`` is True and a ``None``
    prediction never matches a present expected value.
    """
    expected_value = expected_evidence.value if expected_evidence is not None else None
    predicted_value = predicted_evidence.value if predicted_evidence is not None else None
    return _canonical_value(expected_value) == _canonical_value(predicted_value)


@dataclass(frozen=True)
class CaseResult:
    """Per-case scoring outcome; the input unit for :func:`aggregate`."""

    case_id: str
    expected_type: DocumentType
    predicted_type: DocumentType
    classification_correct: bool
    is_false_positive: bool
    is_missed: bool
    fields: dict[str, bool]
    present_fields: frozenset[str]
    evidence_total: int
    evidence_covered: int
    predicted_supplier_gstin: str | None
    expected_line_total: int
    predicted_line_total: int
    exact_line_matches: int
    prediction_error: str | None = None
    cost_usd: Decimal | None = None
    latency_ms: int | None = None
    failure_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready rendering of this result."""
        return {
            "id": self.case_id,
            "expected_document_type": self.expected_type.value,
            "predicted_document_type": self.predicted_type.value,
            "classification_correct": self.classification_correct,
            "false_positive": self.is_false_positive,
            "missed": self.is_missed,
            "fields": dict(self.fields),
            "present_fields": sorted(self.present_fields),
            "evidence_total": self.evidence_total,
            "evidence_covered": self.evidence_covered,
            "predicted_supplier_gstin": self.predicted_supplier_gstin,
            "line_items": {
                "expected_total": self.expected_line_total,
                "predicted_total": self.predicted_line_total,
                "exact_matches": self.exact_line_matches,
            },
            "prediction_error": self.prediction_error,
            "cost_usd": str(self.cost_usd) if self.cost_usd is not None else None,
            "latency_ms": self.latency_ms,
            "failure_kind": self.failure_kind,
        }


def score_case(
    expected: GoldCase,
    predicted: EvidencedInvoiceExtraction | None,
    predicted_type: DocumentType,
    *,
    prediction_error: str | None = None,
    cost_usd: Decimal | None = None,
    latency_ms: int | None = None,
    failure_kind: str | None = None,
) -> CaseResult:
    """Score one gold case against a predicted extraction and type.

    ``predicted=None`` is scored as the empty evidenced extraction (see
    module docstring); ``predicted_type`` is the *effective* predicted
    type (the runner already applies any confidence gate), so
    classification correctness is plain equality with the expected type.
    """
    predicted_effective = predicted if predicted is not None else EvidencedInvoiceExtraction()

    fields: dict[str, bool] = {}
    present: set[str] = set()
    evidence_total = 0
    evidence_covered = 0
    for field_name in FIELD_NAMES:
        expected_evidence: FieldEvidence[Any] = getattr(expected.expected, field_name)
        predicted_evidence: FieldEvidence[Any] = getattr(predicted_effective, field_name)
        fields[field_name] = compare_field(expected_evidence, predicted_evidence)
        if expected_evidence.value is not None or predicted_evidence.value is not None:
            present.add(field_name)
        if expected_evidence.value is not None and expected_evidence.page is not None:
            evidence_total += 1
            if predicted_evidence.page is not None:
                evidence_covered += 1

    expected_lines = expected.expected.lines
    predicted_lines = predicted_effective.lines
    exact_line_matches = sum(
        1
        for expected_line, predicted_line in zip(expected_lines, predicted_lines, strict=False)
        if expected_line == predicted_line
    )

    expected_type = expected.expected_document_type
    return CaseResult(
        case_id=expected.id,
        expected_type=expected_type,
        predicted_type=predicted_type,
        classification_correct=predicted_type == expected_type,
        is_false_positive=(
            expected_type not in INVOICE_FAMILY_TYPES and predicted_type in INVOICE_FAMILY_TYPES
        ),
        is_missed=(
            expected_type in INVOICE_FAMILY_TYPES and predicted_type not in INVOICE_FAMILY_TYPES
        ),
        fields=fields,
        present_fields=frozenset(present),
        evidence_total=evidence_total,
        evidence_covered=evidence_covered,
        predicted_supplier_gstin=predicted_effective.supplier_gstin.value,
        expected_line_total=len(expected_lines),
        predicted_line_total=len(predicted_lines),
        exact_line_matches=exact_line_matches,
        prediction_error=prediction_error,
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        failure_kind=failure_kind,
    )


def aggregate(results: Iterable[CaseResult]) -> dict[str, Any]:
    """Aggregate per-case results into the report dict (see module docstring).

    Accuracies/coverage/rates are ``None`` (JSON ``null``) when their
    denominator is zero, rather than a fabricated ``0.0``/``1.0``.
    """
    scored = list(results)

    per_field_counts: dict[str, dict[str, int]] = {
        field_name: {"correct": 0, "total": 0} for field_name in FIELD_NAMES
    }
    for result in scored:
        for field_name in result.present_fields:
            per_field_counts[field_name]["total"] += 1
            if result.fields.get(field_name, False):
                per_field_counts[field_name]["correct"] += 1

    per_field: dict[str, dict[str, Any]] = {}
    for field_name in FIELD_NAMES:
        correct = per_field_counts[field_name]["correct"]
        total = per_field_counts[field_name]["total"]
        per_field[field_name] = {
            "correct": correct,
            "total": total,
            "accuracy": (correct / total) if total else None,
        }

    classification_correct = sum(1 for result in scored if result.classification_correct)
    classification_total = len(scored)

    evidence_total = sum(result.evidence_total for result in scored)
    evidence_covered = sum(result.evidence_covered for result in scored)

    predicted_gstins = [
        result.predicted_supplier_gstin
        for result in scored
        if result.predicted_supplier_gstin is not None
    ]
    gstin_valid = sum(1 for gstin in predicted_gstins if is_valid_gstin(gstin))

    costs = [result.cost_usd for result in scored if result.cost_usd is not None]
    cost_total_usd = str(sum(costs, Decimal("0"))) if costs else None
    cost_missing_rate = (
        (classification_total - len(costs)) / classification_total if classification_total else None
    )

    latencies: list[int] = []
    for result in scored:
        if result.latency_ms is not None:
            latencies.append(result.latency_ms)
    latencies.sort()

    def _nearest_rank(percentile: float) -> int | None:
        if not latencies:
            return None
        rank = math.ceil(percentile / 100 * len(latencies))
        return latencies[max(rank, 1) - 1]

    failure_counts: dict[str, int] = {}
    for result in scored:
        if result.failure_kind is not None:
            failure_counts[result.failure_kind] = failure_counts.get(result.failure_kind, 0) + 1
    failure_rate_by_kind = {kind: failure_counts[kind] for kind in sorted(failure_counts)}

    return {
        "cases": classification_total,
        "per_field": per_field,
        "classification": {
            "correct": classification_correct,
            "total": classification_total,
            "accuracy": (classification_correct / classification_total)
            if classification_total
            else None,
            "false_positive": sum(1 for result in scored if result.is_false_positive),
            "missed": sum(1 for result in scored if result.is_missed),
        },
        "evidence_coverage": (evidence_covered / evidence_total) if evidence_total else None,
        "gstin_valid_rate": (gstin_valid / len(predicted_gstins)) if predicted_gstins else None,
        "line_items": {
            "expected_total": sum(result.expected_line_total for result in scored),
            "predicted_total": sum(result.predicted_line_total for result in scored),
            "exact_matches": sum(result.exact_line_matches for result in scored),
        },
        "cost_total_usd": cost_total_usd,
        "cost_missing_rate": cost_missing_rate,
        "latency_p50": _nearest_rank(50),
        "latency_p95": _nearest_rank(95),
        "failure_rate_by_kind": failure_rate_by_kind,
    }
