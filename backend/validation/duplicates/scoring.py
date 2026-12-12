"""Duplicate-candidate scoring (spec SOP-005 / T-3.3).

Pure, deterministic scoring logic: given a query document's identifying
signals and an iterable of existing documents' signals, return the
existing documents that look like duplicates of the query, each with a
single score taken from the highest applicable tier.

Signals (SOP-005): exact file hash (``sha256``), supplier GSTIN, invoice
number, invoice date, gross (grand total) amount, and client id.

Rules frozen for T-3.3:

* Scores are **not cumulative**: each existing document earns only the
  single highest tier it qualifies for.
* A document belonging to a different client (both client ids present
  and unequal) is never a candidate, except via the content-hash tier:
  identical content uploaded for another client is still flagged.
* Missing values never match: ``None``/empty fields do not count as
  equal to each other.
* The query document itself (same ``document_id``) is excluded.
* Only candidates at or above ``DUPLICATE_SCORE_THRESHOLD`` (0.700) are
  returned, sorted deterministically by ``(-score, document_id)``.

This module is deliberately standalone pure logic: no I/O, no database,
and no import of the validation engine (T-3.1). It never deletes or
rejects anything; a candidate is a flag for human review (VAL-009).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

DUPLICATE_SCORE_THRESHOLD: Decimal = Decimal("0.700")
"""Minimum score for a document to be reported as a duplicate candidate."""

_SCORE_SHA256: Decimal = Decimal("1.000")
_SCORE_CLIENT_GSTIN_INVOICE: Decimal = Decimal("0.950")
_SCORE_CLIENT_INVOICE_DATE: Decimal = Decimal("0.900")
_SCORE_CLIENT_INVOICE: Decimal = Decimal("0.800")
_SCORE_CLIENT_AMOUNT_DATE_NAME: Decimal = Decimal("0.700")

_REASON_SHA256: tuple[str, ...] = ("identical content hash",)
_REASON_CLIENT_GSTIN_INVOICE: tuple[str, ...] = ("same client, supplier GSTIN and invoice number",)
_REASON_CLIENT_INVOICE_DATE: tuple[str, ...] = ("same client, invoice number and invoice date",)
_REASON_CLIENT_INVOICE: tuple[str, ...] = ("same client and invoice number",)
_REASON_CLIENT_AMOUNT_DATE_NAME: tuple[str, ...] = (
    "same client, grand total, invoice date and supplier name",
)


@dataclass(frozen=True, slots=True)
class DuplicateSubject:
    """Identifying signals of one document for duplicate scoring.

    Absent signals are ``None``; they never count as a match against a
    likewise-absent signal on another document.
    """

    document_id: str
    client_id: str | None = None
    sha256: str | None = None
    supplier_gstin: str | None = None
    supplier_name: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    grand_total_amount: Decimal | None = None


@dataclass(frozen=True, slots=True)
class DuplicateCandidate:
    """One existing document scored as a possible duplicate.

    ``score`` is in ``0..1``; ``matched_fields`` and ``reasons`` describe
    the tier that produced the score, in the frozen tier order.
    """

    document_id: str
    score: Decimal
    matched_fields: tuple[str, ...]
    reasons: tuple[str, ...]


def _is_present(value: str | None) -> bool:
    """Return True when a string signal is present and non-empty."""
    return value is not None and value.strip() != ""


def _strings_equal(left: str | None, right: str | None) -> bool:
    """Return True when both string signals are present and exactly equal."""
    return _is_present(left) and _is_present(right) and left == right


def _sha256_equal(left: str | None, right: str | None) -> bool:
    """Return True when both hashes are present and equal case-insensitively."""
    if left is None or right is None:
        return False
    left_normalized = left.strip().casefold()
    right_normalized = right.strip().casefold()
    return left_normalized != "" and left_normalized == right_normalized


def _normalized_supplier_name(value: str | None) -> str | None:
    """Normalize a supplier name: casefold, strip, collapse whitespace."""
    if value is None:
        return None
    normalized = " ".join(value.casefold().split())
    return normalized or None


def _supplier_names_equal(left: str | None, right: str | None) -> bool:
    """Return True when both names are present and equal after normalization."""
    left_normalized = _normalized_supplier_name(left)
    right_normalized = _normalized_supplier_name(right)
    return (
        left_normalized is not None
        and right_normalized is not None
        and left_normalized == right_normalized
    )


def _dates_equal(left: date | None, right: date | None) -> bool:
    """Return True when both dates are present and equal."""
    return left is not None and right is not None and left == right


def _amounts_equal(left: Decimal | None, right: Decimal | None) -> bool:
    """Return True when both amounts are present and equal.

    ``Decimal`` equality is numeric, so ``118.00`` equals ``118.0``.
    """
    return left is not None and right is not None and left == right


def _score_pair(query: DuplicateSubject, existing: DuplicateSubject) -> DuplicateCandidate | None:
    """Score one existing document against the query (highest tier only)."""
    if _sha256_equal(query.sha256, existing.sha256):
        return DuplicateCandidate(
            document_id=existing.document_id,
            score=_SCORE_SHA256,
            matched_fields=("sha256",),
            reasons=_REASON_SHA256,
        )

    # Every remaining tier requires the same (present) client. A different
    # client therefore yields no candidate here; the hash tier above has
    # already had its chance to flag identical content.
    if not _strings_equal(query.client_id, existing.client_id):
        return None

    same_invoice_number = _strings_equal(query.invoice_number, existing.invoice_number)

    if same_invoice_number and _strings_equal(query.supplier_gstin, existing.supplier_gstin):
        return DuplicateCandidate(
            document_id=existing.document_id,
            score=_SCORE_CLIENT_GSTIN_INVOICE,
            matched_fields=("client_id", "supplier_gstin", "invoice_number"),
            reasons=_REASON_CLIENT_GSTIN_INVOICE,
        )

    if same_invoice_number and _dates_equal(query.invoice_date, existing.invoice_date):
        return DuplicateCandidate(
            document_id=existing.document_id,
            score=_SCORE_CLIENT_INVOICE_DATE,
            matched_fields=("client_id", "invoice_date", "invoice_number"),
            reasons=_REASON_CLIENT_INVOICE_DATE,
        )

    if same_invoice_number:
        return DuplicateCandidate(
            document_id=existing.document_id,
            score=_SCORE_CLIENT_INVOICE,
            matched_fields=("client_id", "invoice_number"),
            reasons=_REASON_CLIENT_INVOICE,
        )

    if (
        _amounts_equal(query.grand_total_amount, existing.grand_total_amount)
        and _dates_equal(query.invoice_date, existing.invoice_date)
        and _supplier_names_equal(query.supplier_name, existing.supplier_name)
    ):
        return DuplicateCandidate(
            document_id=existing.document_id,
            score=_SCORE_CLIENT_AMOUNT_DATE_NAME,
            matched_fields=(
                "client_id",
                "grand_total_amount",
                "invoice_date",
                "supplier_name",
            ),
            reasons=_REASON_CLIENT_AMOUNT_DATE_NAME,
        )

    return None


def find_duplicate_candidates(
    query: DuplicateSubject, existing: Iterable[DuplicateSubject]
) -> list[DuplicateCandidate]:
    """Return duplicate candidates for ``query`` among ``existing``.

    Each existing document is scored at the single highest applicable
    tier. The query document itself is excluded. Candidates scoring at
    or above ``DUPLICATE_SCORE_THRESHOLD`` are returned sorted by
    ``(-score, document_id)``, so the result is deterministic regardless
    of the iteration order of ``existing``.
    """
    candidates: list[DuplicateCandidate] = []
    for subject in existing:
        if subject.document_id == query.document_id:
            continue
        candidate = _score_pair(query, subject)
        if candidate is not None and candidate.score >= DUPLICATE_SCORE_THRESHOLD:
            candidates.append(candidate)
    candidates.sort(key=lambda candidate: (-candidate.score, candidate.document_id))
    return candidates


def to_rule_evidence(candidate: DuplicateCandidate) -> dict[str, Any]:
    """Render a candidate as VAL-009 rule evidence.

    The validation engine consumes ``duplicate_candidates`` as a tuple of
    plain dicts, so the score is rendered as a string via ``str(score)``
    (preserving the tier's decimal places, e.g. ``"1.000"``) and
    ``matched_fields`` as a list.
    """
    return {
        "document_id": candidate.document_id,
        "score": str(candidate.score),
        "matched_fields": list(candidate.matched_fields),
    }
