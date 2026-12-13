"""Unit tests for duplicate-candidate scoring (T-3.3, spec SOP-005/VAL-009)."""

from dataclasses import FrozenInstanceError
from datetime import date
from decimal import Decimal

import pytest

from backend.validation.duplicates import (
    DUPLICATE_SCORE_THRESHOLD,
    DuplicateCandidate,
    DuplicateSubject,
    find_duplicate_candidates,
    to_rule_evidence,
)

pytestmark = pytest.mark.unit

_INVOICE_DATE = date(2026, 1, 15)
_OTHER_DATE = date(2026, 2, 20)
_GSTIN = "29ABCDE1234F1Z5"
_OTHER_GSTIN = "27AAECE1234F1Z5"
_SHA256 = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def subject(
    document_id: str,
    *,
    client_id: str | None = "client-1",
    sha256: str | None = None,
    supplier_gstin: str | None = _GSTIN,
    supplier_name: str | None = "Acme Suppliers Pvt Ltd",
    invoice_number: str | None = "INV-001",
    invoice_date: date | None = _INVOICE_DATE,
    grand_total_amount: Decimal | None = Decimal("118.00"),
) -> DuplicateSubject:
    """Build a subject with sensible defaults, overridable per test."""
    return DuplicateSubject(
        document_id=document_id,
        client_id=client_id,
        sha256=sha256,
        supplier_gstin=supplier_gstin,
        supplier_name=supplier_name,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        grand_total_amount=grand_total_amount,
    )


# ---------------------------------------------------------------------------
# Tier positives
# ---------------------------------------------------------------------------


def test_sha256_tier_scores_one() -> None:
    query = subject("doc-query", sha256=_SHA256)
    existing = subject(
        "doc-existing",
        sha256=_SHA256,
        client_id="client-2",
        supplier_gstin=_OTHER_GSTIN,
        supplier_name="Other Supplier",
        invoice_number="INV-999",
        invoice_date=_OTHER_DATE,
        grand_total_amount=Decimal("999.00"),
    )

    candidates = find_duplicate_candidates(query, [existing])

    assert candidates == [
        DuplicateCandidate(
            document_id="doc-existing",
            score=Decimal("1.000"),
            matched_fields=("sha256",),
            reasons=("identical content hash",),
        )
    ]


def test_sha256_match_is_case_insensitive() -> None:
    query = subject("doc-query", sha256=_SHA256.upper())
    existing = subject("doc-existing", sha256=_SHA256.lower(), invoice_number="INV-999")

    candidates = find_duplicate_candidates(query, [existing])

    assert [candidate.score for candidate in candidates] == [Decimal("1.000")]


def test_client_gstin_invoice_tier_scores_0950() -> None:
    query = subject("doc-query")
    existing = subject(
        "doc-existing",
        invoice_date=_OTHER_DATE,
        grand_total_amount=Decimal("555.00"),
        supplier_name="Different Name",
    )

    candidates = find_duplicate_candidates(query, [existing])

    assert candidates == [
        DuplicateCandidate(
            document_id="doc-existing",
            score=Decimal("0.950"),
            matched_fields=("client_id", "supplier_gstin", "invoice_number"),
            reasons=("same client, supplier GSTIN and invoice number",),
        )
    ]


def test_client_invoice_date_tier_scores_0900() -> None:
    query = subject("doc-query")
    existing = subject(
        "doc-existing",
        supplier_gstin=_OTHER_GSTIN,
        grand_total_amount=Decimal("555.00"),
        supplier_name="Different Name",
    )

    candidates = find_duplicate_candidates(query, [existing])

    assert candidates == [
        DuplicateCandidate(
            document_id="doc-existing",
            score=Decimal("0.900"),
            matched_fields=("client_id", "invoice_date", "invoice_number"),
            reasons=("same client, invoice number and invoice date",),
        )
    ]


def test_client_invoice_tier_scores_0800() -> None:
    query = subject("doc-query")
    existing = subject(
        "doc-existing",
        supplier_gstin=_OTHER_GSTIN,
        invoice_date=_OTHER_DATE,
        grand_total_amount=Decimal("555.00"),
        supplier_name="Different Name",
    )

    candidates = find_duplicate_candidates(query, [existing])

    assert candidates == [
        DuplicateCandidate(
            document_id="doc-existing",
            score=Decimal("0.800"),
            matched_fields=("client_id", "invoice_number"),
            reasons=("same client and invoice number",),
        )
    ]


def test_client_amount_date_name_tier_scores_0700_at_threshold() -> None:
    query = subject("doc-query")
    existing = subject(
        "doc-existing",
        supplier_gstin=_OTHER_GSTIN,
        invoice_number="INV-999",
        # 118.0 == 118.00 numerically: Decimal equality must match.
        grand_total_amount=Decimal("118.0"),
    )

    candidates = find_duplicate_candidates(query, [existing])

    assert candidates == [
        DuplicateCandidate(
            document_id="doc-existing",
            score=Decimal("0.700"),
            matched_fields=(
                "client_id",
                "grand_total_amount",
                "invoice_date",
                "supplier_name",
            ),
            reasons=("same client, grand total, invoice date and supplier name",),
        )
    ]
    assert candidates[0].score >= DUPLICATE_SCORE_THRESHOLD


def test_amount_decimal_equality_118_00_equals_118_0() -> None:
    query = subject("doc-query", grand_total_amount=Decimal("118.00"), invoice_number="INV-Q")
    existing = subject(
        "doc-existing",
        grand_total_amount=Decimal("118.0"),
        invoice_number="INV-E",
    )

    candidates = find_duplicate_candidates(query, [existing])

    assert [candidate.score for candidate in candidates] == [Decimal("0.700")]


def test_supplier_name_normalization_case_and_whitespace() -> None:
    query = subject(
        "doc-query",
        supplier_name="  ACME   Suppliers\n\tPvt   Ltd ",
        invoice_number="INV-Q",
    )
    existing = subject(
        "doc-existing",
        supplier_name="acme suppliers pvt ltd",
        invoice_number="INV-E",
    )

    candidates = find_duplicate_candidates(query, [existing])

    assert [candidate.score for candidate in candidates] == [Decimal("0.700")]


# ---------------------------------------------------------------------------
# Tier selection: single highest applicable tier, never cumulative
# ---------------------------------------------------------------------------


def test_sha256_beats_lower_tiers_exact_tier_selection() -> None:
    query = subject("doc-query", sha256=_SHA256)
    # Matches every lower tier too (same client, GSTIN, invoice, date,
    # amount and name); only the hash tier may be reported, once.
    existing = subject("doc-existing", sha256=_SHA256)

    candidates = find_duplicate_candidates(query, [existing])

    assert len(candidates) == 1
    assert candidates[0].score == Decimal("1.000")
    assert candidates[0].matched_fields == ("sha256",)
    assert candidates[0].reasons == ("identical content hash",)


def test_gstin_tier_beats_invoice_date_tier() -> None:
    query = subject("doc-query")
    existing = subject("doc-existing")  # matches GSTIN, invoice and date tiers

    candidates = find_duplicate_candidates(query, [existing])

    assert len(candidates) == 1
    assert candidates[0].score == Decimal("0.950")


# ---------------------------------------------------------------------------
# Different client: hash tier only
# ---------------------------------------------------------------------------


def test_different_client_flagged_via_sha_only() -> None:
    query = subject("doc-query", sha256=_SHA256)
    existing = subject("doc-existing", client_id="client-2", sha256=_SHA256)

    candidates = find_duplicate_candidates(query, [existing])

    assert [candidate.score for candidate in candidates] == [Decimal("1.000")]
    assert candidates[0].matched_fields == ("sha256",)


def test_different_client_never_flagged_without_sha_match() -> None:
    query = subject("doc-query", sha256=_SHA256)
    # Every non-hash signal matches, but the client differs and the
    # hashes differ: no tier may fire.
    existing = subject("doc-existing", client_id="client-2", sha256="0" * 64)

    assert find_duplicate_candidates(query, [existing]) == []


# ---------------------------------------------------------------------------
# Missing / empty fields never match
# ---------------------------------------------------------------------------


def test_none_fields_do_not_match_each_other() -> None:
    query = subject(
        "doc-query",
        sha256=None,
        supplier_gstin=None,
        supplier_name=None,
        invoice_number=None,
        invoice_date=None,
        grand_total_amount=None,
    )
    existing = subject(
        "doc-existing",
        sha256=None,
        supplier_gstin=None,
        supplier_name=None,
        invoice_number=None,
        invoice_date=None,
        grand_total_amount=None,
    )

    assert find_duplicate_candidates(query, [existing]) == []


def test_missing_client_on_both_sides_never_matches_lower_tiers() -> None:
    query = subject("doc-query", client_id=None)
    existing = subject("doc-existing", client_id=None)

    assert find_duplicate_candidates(query, [existing]) == []


def test_empty_strings_do_not_match() -> None:
    query = subject(
        "doc-query",
        supplier_gstin="",
        supplier_name="",
        invoice_number="",
        invoice_date=_INVOICE_DATE,
        grand_total_amount=Decimal("118.00"),
    )
    existing = subject(
        "doc-existing",
        supplier_gstin="",
        supplier_name="",
        invoice_number="",
        invoice_date=_OTHER_DATE,
        grand_total_amount=Decimal("999.00"),
    )

    assert find_duplicate_candidates(query, [existing]) == []


def test_whitespace_only_supplier_name_does_not_match() -> None:
    query = subject("doc-query", supplier_name="   ", invoice_number="INV-Q")
    existing = subject("doc-existing", supplier_name="  ", invoice_number="INV-E")

    assert find_duplicate_candidates(query, [existing]) == []


# ---------------------------------------------------------------------------
# Below threshold / self / empty input
# ---------------------------------------------------------------------------


def test_below_threshold_combinations_return_nothing() -> None:
    query = subject("doc-query")
    existing = subject(
        "doc-existing",
        supplier_gstin=_OTHER_GSTIN,
        supplier_name="Different Supplier",
        invoice_number="INV-999",
        # Same client, date and amount as the query, but the supplier
        # name differs and no invoice signal matches: below threshold.
    )

    assert find_duplicate_candidates(query, [existing]) == []


def test_self_match_is_excluded() -> None:
    query = subject("doc-query", sha256=_SHA256)
    identical_self = subject("doc-query", sha256=_SHA256)

    assert find_duplicate_candidates(query, [identical_self]) == []


def test_empty_existing_returns_empty_list() -> None:
    assert find_duplicate_candidates(subject("doc-query"), []) == []


def test_accepts_any_iterable_existing() -> None:
    query = subject("doc-query")
    existing = subject("doc-existing", invoice_date=_OTHER_DATE)

    candidates = find_duplicate_candidates(query, (item for item in [existing]))

    assert [candidate.document_id for candidate in candidates] == ["doc-existing"]


# ---------------------------------------------------------------------------
# Deterministic ordering
# ---------------------------------------------------------------------------


def test_ordering_is_deterministic_regardless_of_input_order() -> None:
    query = subject("doc-query", sha256=_SHA256)
    by_hash = subject("doc-m", sha256=_SHA256, invoice_number="INV-999")
    by_gstin_a = subject("doc-a")
    by_gstin_b = subject(
        "doc-b",
        supplier_gstin=_OTHER_GSTIN,
        invoice_date=_OTHER_DATE,
        grand_total_amount=Decimal("1.00"),
        supplier_name="Other",
    )
    by_invoice = subject(
        "doc-c",
        supplier_gstin=_OTHER_GSTIN,
        invoice_date=_OTHER_DATE,
        grand_total_amount=Decimal("2.00"),
        supplier_name="Other",
    )
    existing = [by_invoice, by_gstin_b, by_hash, by_gstin_a]

    forward = find_duplicate_candidates(query, existing)
    reversed_result = find_duplicate_candidates(query, list(reversed(existing)))
    rotated_result = find_duplicate_candidates(query, existing[2:] + existing[:2])

    assert forward == reversed_result == rotated_result
    # Sorted by (-score, document_id): ties break on document_id.
    assert [(c.document_id, c.score) for c in forward] == [
        ("doc-m", Decimal("1.000")),
        ("doc-a", Decimal("0.950")),
        ("doc-b", Decimal("0.800")),
        ("doc-c", Decimal("0.800")),
    ]


# ---------------------------------------------------------------------------
# Rule evidence (VAL-009 consumption shape)
# ---------------------------------------------------------------------------


def test_to_rule_evidence_shape() -> None:
    candidate = DuplicateCandidate(
        document_id="doc-existing",
        score=Decimal("1.000"),
        matched_fields=("sha256",),
        reasons=("identical content hash",),
    )

    evidence = to_rule_evidence(candidate)

    assert evidence == {
        "document_id": "doc-existing",
        "score": "1.000",
        "matched_fields": ["sha256"],
    }


def test_to_rule_evidence_from_find_result() -> None:
    query = subject("doc-query", sha256=_SHA256)
    existing = subject("doc-existing", sha256=_SHA256)

    candidates = find_duplicate_candidates(query, [existing])
    evidence = [to_rule_evidence(candidate) for candidate in candidates]

    assert evidence == [
        {"document_id": "doc-existing", "score": "1.000", "matched_fields": ["sha256"]}
    ]


# ---------------------------------------------------------------------------
# Dataclass contract
# ---------------------------------------------------------------------------


def test_subjects_and_candidates_are_frozen() -> None:
    target = subject("doc-query")
    with pytest.raises(FrozenInstanceError):
        target.document_id = "doc-other"  # type: ignore[misc]

    candidate = DuplicateCandidate(
        document_id="doc-existing",
        score=Decimal("0.800"),
        matched_fields=("client_id", "invoice_number"),
        reasons=("same client and invoice number",),
    )
    with pytest.raises(FrozenInstanceError):
        candidate.score = Decimal("0.900")  # type: ignore[misc]


def test_threshold_is_0700() -> None:
    assert Decimal("0.700") == DUPLICATE_SCORE_THRESHOLD
