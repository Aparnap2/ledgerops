"""Deterministic validation rules VAL-001..VAL-010 (T-3.2).

Each rule is tested in isolation against a hand-built ``ValidationContext``;
expected codes, severities, fields and evidence are hand-written literals,
never derived from the rule constants. All money is ``Decimal`` (no floats).
The GSTIN check character below is an independent re-implementation of the
mod-36 algorithm used only to construct valid fixtures.
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from contracts.extraction.models import InvoiceExtraction, InvoiceLine, Money

from backend.validation.duplicates.scoring import DuplicateCandidate, to_rule_evidence
from backend.validation.engine import ValidationEngine
from backend.validation.registry import (
    RuleRegistry,
    SupplierMaster,
    ValidationConfig,
    ValidationContext,
)
from backend.validation.rules import (
    DateValidityRule,
    DuplicateCandidateRule,
    GrandTotalRule,
    GstinFormatRule,
    LineTotalsRule,
    PeriodPlausibilityRule,
    RequiredFieldsRule,
    SupplierMatchRule,
    SupportingDocumentRule,
    TaxReconciliationRule,
    build_default_engine,
    register_all,
)

pytestmark = pytest.mark.unit

_GSTIN_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _check_character(first_fourteen: str) -> str:
    """Independent GSTIN mod-36 check character for the first 14 chars."""
    total = 0
    for index, char in enumerate(first_fourteen):
        factor = 1 if index % 2 == 0 else 2
        product = factor * _GSTIN_ALPHABET.index(char)
        total += product // 36 + product % 36
    return _GSTIN_ALPHABET[(36 - (total % 36)) % 36]


def _valid_gstin(first_fourteen: str) -> str:
    """Append the computed check character to a 14-char GSTIN prefix."""
    assert len(first_fourteen) == 14
    return first_fourteen + _check_character(first_fourteen)


def _mutated_gstin(gstin: str) -> str:
    """Return ``gstin`` with the check character changed to a different char."""
    last = gstin[-1]
    replacement = _GSTIN_ALPHABET[(_GSTIN_ALPHABET.index(last) + 1) % 36]
    return gstin[:-1] + replacement


SUPPLIER_GSTIN = _valid_gstin("29ABCDE1234F1Z")
BUYER_GSTIN = _valid_gstin("27PQRST5678K2Z")


def _money(amount: str) -> Money:
    return Money(amount=Decimal(amount))


def _valid_line() -> InvoiceLine:
    return InvoiceLine(
        description="Consulting services",
        quantity=Decimal("10"),
        unit_price=_money("10.00"),
        taxable_value=_money("100.00"),
        tax_rate=Decimal("18"),
        tax_amount=_money("18.00"),
        total_amount=_money("100.00"),
    )


def _valid_extraction() -> InvoiceExtraction:
    """A fully valid invoice: every rule VAL-001..VAL-008 passes on it."""
    return InvoiceExtraction(
        supplier_name="Acme Traders",
        supplier_gstin=SUPPLIER_GSTIN,
        buyer_name="Buyer Co",
        buyer_gstin=BUYER_GSTIN,
        invoice_number="INV-1",
        invoice_date=date(2026, 1, 15),
        due_date=date(2026, 2, 14),
        taxable_value=_money("100.00"),
        cgst=_money("9.00"),
        sgst=_money("9.00"),
        grand_total=_money("118.00"),
        lines=[_valid_line()],
    )


def _with(extraction: InvoiceExtraction, **updates: Any) -> InvoiceExtraction:
    return extraction.model_copy(update=updates)


def _context(
    extraction: InvoiceExtraction,
    *,
    received_at: datetime | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
    supplier_master: SupplierMaster | None = None,
    duplicate_candidates: tuple[dict[str, Any], ...] = (),
    has_supporting_document: bool = False,
    require_supporting_document: bool = False,
    config: ValidationConfig | None = None,
) -> ValidationContext:
    return ValidationContext(
        extraction=extraction,
        received_at=received_at,
        period_start=period_start,
        period_end=period_end,
        supplier_master=supplier_master,
        duplicate_candidates=duplicate_candidates,
        has_supporting_document=has_supporting_document,
        require_supporting_document=require_supporting_document,
        config=config if config is not None else ValidationConfig(),
    )


# --- Rule identity ------------------------------------------------------------


def test_all_rule_classes_carry_frozen_ids_and_version() -> None:
    rules = [
        RequiredFieldsRule(),
        DateValidityRule(),
        PeriodPlausibilityRule(),
        GstinFormatRule(),
        SupplierMatchRule(),
        LineTotalsRule(),
        TaxReconciliationRule(),
        GrandTotalRule(),
        DuplicateCandidateRule(),
        SupportingDocumentRule(),
    ]

    assert [(rule.id, rule.version) for rule in rules] == [
        ("VAL-001", 1),
        ("VAL-002", 1),
        ("VAL-003", 1),
        ("VAL-004", 1),
        ("VAL-005", 1),
        ("VAL-006", 1),
        ("VAL-007", 1),
        ("VAL-008", 1),
        ("VAL-009", 1),
        ("VAL-010", 1),
    ]


def test_register_all_registers_exactly_the_ten_rules() -> None:
    registry = RuleRegistry()
    register_all(registry)

    assert [(rule.id, rule.version) for rule in registry.rules()] == [
        (f"VAL-00{i}", 1) for i in range(1, 10)
    ] + [("VAL-010", 1)]


# --- VAL-001 RequiredFieldsRule ------------------------------------------------


def test_val001_valid_invoice_passes() -> None:
    assert RequiredFieldsRule().evaluate(_context(_valid_extraction())) == []


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("supplier_name", None),
        ("supplier_name", "   "),
        ("invoice_number", None),
        ("invoice_number", ""),
        ("invoice_date", None),
        ("grand_total", None),
    ],
)
def test_val001_each_missing_required_field_is_one_issue(field_name: str, value: Any) -> None:
    extraction = _with(_valid_extraction(), **{field_name: value})

    issues = RequiredFieldsRule().evaluate(_context(extraction))

    assert len(issues) == 1
    issue = issues[0]
    assert issue.code == "VAL-001"
    assert issue.severity == "HIGH"
    assert issue.field == field_name
    assert issue.evidence == {}


def test_val001_empty_extraction_reports_all_four_fields() -> None:
    issues = RequiredFieldsRule().evaluate(_context(InvoiceExtraction()))

    assert {issue.field for issue in issues} == {
        "supplier_name",
        "invoice_number",
        "invoice_date",
        "grand_total",
    }
    assert all(issue.code == "VAL-001" and issue.severity == "HIGH" for issue in issues)


# --- VAL-002 DateValidityRule ---------------------------------------------------


def test_val002_valid_dates_pass() -> None:
    ctx = _context(
        _valid_extraction(),
        received_at=datetime(2026, 1, 15, 9, 30, tzinfo=UTC),
    )

    assert DateValidityRule().evaluate(ctx) == []


def test_val002_future_invoice_date_is_flagged() -> None:
    ctx = _context(
        _valid_extraction(),
        received_at=datetime(2026, 1, 14, 9, 30, tzinfo=UTC),
    )

    issues = DateValidityRule().evaluate(ctx)

    assert len(issues) == 1
    assert issues[0].code == "VAL-002"
    assert issues[0].severity == "HIGH"
    assert issues[0].field == "invoice_date"
    assert issues[0].evidence == {"expected": "2026-01-14", "extracted": "2026-01-15"}


def test_val002_no_received_at_skips_future_check() -> None:
    assert DateValidityRule().evaluate(_context(_valid_extraction())) == []


def test_val002_due_date_before_invoice_date_is_flagged() -> None:
    extraction = _with(_valid_extraction(), due_date=date(2026, 1, 14))

    issues = DateValidityRule().evaluate(_context(extraction))

    assert len(issues) == 1
    assert issues[0].code == "VAL-002"
    assert issues[0].field == "due_date"
    assert issues[0].evidence == {"expected": "2026-01-15", "extracted": "2026-01-14"}


@pytest.mark.parametrize("due_date", [date(2026, 1, 15), date(2026, 1, 16)])
def test_val002_due_date_on_or_after_invoice_date_passes(due_date: date) -> None:
    extraction = _with(_valid_extraction(), due_date=due_date)

    assert DateValidityRule().evaluate(_context(extraction)) == []


def test_val002_absent_dates_are_skipped() -> None:
    extraction = _with(_valid_extraction(), invoice_date=None, due_date=date(2020, 1, 1))

    assert DateValidityRule().evaluate(_context(extraction)) == []


# --- VAL-003 PeriodPlausibilityRule ----------------------------------------------


@pytest.mark.parametrize("invoice_date", [date(2026, 1, 1), date(2026, 1, 15), date(2026, 1, 31)])
def test_val003_invoice_date_inside_inclusive_period_passes(invoice_date: date) -> None:
    extraction = _with(_valid_extraction(), invoice_date=invoice_date)
    ctx = _context(extraction, period_start=date(2026, 1, 1), period_end=date(2026, 1, 31))

    assert PeriodPlausibilityRule().evaluate(ctx) == []


@pytest.mark.parametrize("invoice_date", [date(2025, 12, 31), date(2026, 2, 1)])
def test_val003_invoice_date_outside_period_is_flagged(invoice_date: date) -> None:
    extraction = _with(_valid_extraction(), invoice_date=invoice_date)
    ctx = _context(extraction, period_start=date(2026, 1, 1), period_end=date(2026, 1, 31))

    issues = PeriodPlausibilityRule().evaluate(ctx)

    assert len(issues) == 1
    assert issues[0].code == "VAL-003"
    assert issues[0].severity == "MEDIUM"
    assert issues[0].field == "invoice_date"
    assert issues[0].evidence == {
        "expected": "2026-01-01..2026-01-31",
        "extracted": invoice_date.isoformat(),
    }


def test_val003_skipped_when_period_or_invoice_date_absent() -> None:
    rule = PeriodPlausibilityRule()
    outside = _with(_valid_extraction(), invoice_date=date(2025, 1, 1))

    assert rule.evaluate(_context(outside)) == []
    assert rule.evaluate(_context(outside, period_start=date(2026, 1, 1))) == []
    assert rule.evaluate(_context(outside, period_end=date(2026, 1, 31))) == []
    no_invoice_date = _with(_valid_extraction(), invoice_date=None)
    ctx = _context(no_invoice_date, period_start=date(2026, 1, 1), period_end=date(2026, 1, 31))
    assert rule.evaluate(ctx) == []


# --- VAL-004 GstinFormatRule -------------------------------------------------------


def test_val004_valid_gstins_pass() -> None:
    assert GstinFormatRule().evaluate(_context(_valid_extraction())) == []


def test_val004_absent_gstins_are_skipped() -> None:
    extraction = _with(_valid_extraction(), supplier_gstin=None, buyer_gstin=None)

    assert GstinFormatRule().evaluate(_context(extraction)) == []


@pytest.mark.parametrize(
    "bad_gstin",
    [
        "29ABCDE1234F1Z",  # too short (14 chars)
        "29ABCDE1234F1Z55",  # too long (16 chars)
        "29abcde1234F1Z5",  # lowercase letters
        "29ABCDE1234F125",  # 14th character is not Z
        "29ABCDE1234F0Z5",  # 13th character is 0
        "INVALID",
    ],
)
def test_val004_malformed_gstin_is_flagged(bad_gstin: str) -> None:
    extraction = _with(_valid_extraction(), supplier_gstin=bad_gstin)

    issues = GstinFormatRule().evaluate(_context(extraction))

    assert len(issues) == 1
    assert issues[0].code == "VAL-004"
    assert issues[0].severity == "HIGH"
    assert issues[0].field == "supplier_gstin"
    assert issues[0].evidence == {
        "extracted": bad_gstin,
        "expected": "valid GSTIN format/checksum",
    }


def test_val004_bad_check_character_is_flagged_when_checksum_enabled() -> None:
    extraction = _with(_valid_extraction(), supplier_gstin=_mutated_gstin(SUPPLIER_GSTIN))

    issues = GstinFormatRule().evaluate(_context(extraction))

    assert len(issues) == 1
    assert issues[0].field == "supplier_gstin"


def test_val004_bad_check_character_passes_when_checksum_disabled() -> None:
    extraction = _with(_valid_extraction(), supplier_gstin=_mutated_gstin(SUPPLIER_GSTIN))
    ctx = _context(extraction, config=ValidationConfig(gstin_checksum=False))

    assert GstinFormatRule().evaluate(ctx) == []


def test_val004_both_gstin_fields_bad_gives_two_issues() -> None:
    extraction = _with(
        _valid_extraction(),
        supplier_gstin=_mutated_gstin(SUPPLIER_GSTIN),
        buyer_gstin="not-a-gstin",
    )

    issues = GstinFormatRule().evaluate(_context(extraction))

    assert [(issue.code, issue.field) for issue in issues] == [
        ("VAL-004", "supplier_gstin"),
        ("VAL-004", "buyer_gstin"),
    ]


# --- VAL-005 SupplierMatchRule -------------------------------------------------------


def test_val005_matching_supplier_passes() -> None:
    master = SupplierMaster(name="Acme Traders", gstin=SUPPLIER_GSTIN)

    issues = SupplierMatchRule().evaluate(_context(_valid_extraction(), supplier_master=master))

    assert issues == []


def test_val005_name_normalization_ignores_case_and_whitespace() -> None:
    master = SupplierMaster(name="  acme   TRADERS ", gstin=SUPPLIER_GSTIN)

    issues = SupplierMatchRule().evaluate(_context(_valid_extraction(), supplier_master=master))

    assert issues == []


def test_val005_no_master_skips_all_checks() -> None:
    extraction = _with(
        _valid_extraction(), supplier_gstin=BUYER_GSTIN, supplier_name="Someone Else"
    )

    assert SupplierMatchRule().evaluate(_context(extraction)) == []


def test_val005_gstin_mismatch_is_flagged() -> None:
    master = SupplierMaster(name="Acme Traders", gstin=BUYER_GSTIN)

    issues = SupplierMatchRule().evaluate(_context(_valid_extraction(), supplier_master=master))

    assert len(issues) == 1
    assert issues[0].code == "VAL-005"
    assert issues[0].severity == "MEDIUM"
    assert issues[0].field == "supplier_gstin"
    assert issues[0].evidence == {"expected": BUYER_GSTIN, "extracted": SUPPLIER_GSTIN}


def test_val005_name_mismatch_is_flagged() -> None:
    master = SupplierMaster(name="Other Traders", gstin=SUPPLIER_GSTIN)

    issues = SupplierMatchRule().evaluate(_context(_valid_extraction(), supplier_master=master))

    assert len(issues) == 1
    assert issues[0].field == "supplier_name"
    assert issues[0].evidence == {
        "expected": "Other Traders",
        "extracted": "Acme Traders",
    }


def test_val005_both_mismatches_give_two_issues() -> None:
    master = SupplierMaster(name="Other Traders", gstin=BUYER_GSTIN)

    issues = SupplierMatchRule().evaluate(_context(_valid_extraction(), supplier_master=master))

    assert [issue.field for issue in issues] == ["supplier_gstin", "supplier_name"]


def test_val005_missing_side_skips_that_comparison() -> None:
    master = SupplierMaster(name=None, gstin=None)
    extraction = _with(_valid_extraction(), supplier_name="Anything")

    assert SupplierMatchRule().evaluate(_context(extraction, supplier_master=master)) == []

    master_with_gstin = SupplierMaster(name="Acme Traders", gstin=SUPPLIER_GSTIN)
    no_gstin = _with(_valid_extraction(), supplier_gstin=None)
    assert SupplierMatchRule().evaluate(_context(no_gstin, supplier_master=master_with_gstin)) == []


# --- VAL-006 LineTotalsRule ------------------------------------------------------------


def test_val006_valid_line_and_taxable_pass() -> None:
    assert LineTotalsRule().evaluate(_context(_valid_extraction())) == []


def test_val006_line_total_mismatch_is_flagged() -> None:
    line = InvoiceLine(
        quantity=Decimal("2"),
        unit_price=_money("50.00"),
        total_amount=_money("90.00"),
    )
    extraction = _with(_valid_extraction(), lines=[line], taxable_value=None)

    issues = LineTotalsRule().evaluate(_context(extraction))

    assert len(issues) == 1
    assert issues[0].code == "VAL-006"
    assert issues[0].severity == "HIGH"
    assert issues[0].field == "lines[0].total_amount"
    assert issues[0].evidence == {
        "expected": "100.00",
        "extracted": "90.00",
        "difference": "10.00",
    }


def test_val006_second_line_index_is_reported() -> None:
    bad_line = InvoiceLine(
        quantity=Decimal("1"),
        unit_price=_money("10.00"),
        total_amount=_money("99.00"),
    )
    extraction = _with(_valid_extraction(), lines=[_valid_line(), bad_line], taxable_value=None)

    issues = LineTotalsRule().evaluate(_context(extraction))

    assert [issue.field for issue in issues] == ["lines[1].total_amount"]


@pytest.mark.parametrize(
    ("total", "expected_issues"),
    [("100.01", 0), ("100.02", 1), ("99.99", 0), ("99.98", 1)],
)
def test_val006_tolerance_boundary(total: str, expected_issues: int) -> None:
    line = InvoiceLine(
        quantity=Decimal("1"),
        unit_price=_money("100.00"),
        total_amount=_money(total),
    )
    extraction = _with(_valid_extraction(), lines=[line], taxable_value=None)

    issues = LineTotalsRule().evaluate(_context(extraction))

    assert len(issues) == expected_issues


@pytest.mark.parametrize(
    "line",
    [
        InvoiceLine(unit_price=_money("10.00"), total_amount=_money("999.00")),
        InvoiceLine(quantity=Decimal("10"), total_amount=_money("999.00")),
        InvoiceLine(quantity=Decimal("10"), unit_price=_money("10.00")),
    ],
)
def test_val006_line_missing_a_factor_is_skipped(line: InvoiceLine) -> None:
    extraction = _with(_valid_extraction(), lines=[line], taxable_value=None)

    assert LineTotalsRule().evaluate(_context(extraction)) == []


def test_val006_line_totals_sum_must_match_taxable_value() -> None:
    lines = [
        InvoiceLine(total_amount=_money("60.00")),
        InvoiceLine(total_amount=_money("30.00")),
    ]
    extraction = _with(_valid_extraction(), lines=lines)

    issues = LineTotalsRule().evaluate(_context(extraction))

    assert len(issues) == 1
    assert issues[0].field == "taxable_value"
    assert issues[0].evidence == {
        "expected": "90.00",
        "extracted": "100.00",
        "difference": "10.00",
    }


def test_val006_aggregate_skipped_without_taxable_or_line_totals() -> None:
    rule = LineTotalsRule()
    no_taxable = _with(
        _valid_extraction(),
        lines=[InvoiceLine(total_amount=_money("1.00"))],
        taxable_value=None,
    )
    assert rule.evaluate(_context(no_taxable)) == []

    no_totals = _with(_valid_extraction(), lines=[InvoiceLine(description="x")])
    assert rule.evaluate(_context(no_totals)) == []


# --- VAL-007 TaxReconciliationRule -------------------------------------------------------


def test_val007_valid_line_tax_passes() -> None:
    extraction = _with(_valid_extraction(), cgst=None, sgst=None, igst=None)

    assert TaxReconciliationRule().evaluate(_context(extraction)) == []


def test_val007_line_tax_mismatch_is_flagged() -> None:
    line = InvoiceLine(
        taxable_value=_money("100.00"),
        tax_rate=Decimal("18"),
        tax_amount=_money("17.00"),
    )
    extraction = _with(_valid_extraction(), lines=[line], cgst=None, sgst=None, igst=None)

    issues = TaxReconciliationRule().evaluate(_context(extraction))

    assert len(issues) == 1
    assert issues[0].code == "VAL-007"
    assert issues[0].severity == "HIGH"
    assert issues[0].field == "lines[0].tax_amount"
    assert issues[0].evidence == {
        "expected": "18.00",
        "extracted": "17.00",
        "difference": "1.00",
    }


@pytest.mark.parametrize(
    ("tax_amount", "expected_issues"),
    [("18.01", 0), ("18.02", 1)],
)
def test_val007_tolerance_boundary(tax_amount: str, expected_issues: int) -> None:
    line = InvoiceLine(
        taxable_value=_money("100.00"),
        tax_rate=Decimal("18"),
        tax_amount=_money(tax_amount),
    )
    extraction = _with(_valid_extraction(), lines=[line], cgst=None, sgst=None, igst=None)

    issues = TaxReconciliationRule().evaluate(_context(extraction))

    assert len(issues) == expected_issues


@pytest.mark.parametrize(
    "line",
    [
        InvoiceLine(tax_rate=Decimal("18"), tax_amount=_money("999.00")),
        InvoiceLine(taxable_value=_money("100.00"), tax_amount=_money("999.00")),
        InvoiceLine(taxable_value=_money("100.00"), tax_rate=Decimal("18")),
    ],
)
def test_val007_line_missing_a_factor_is_skipped(line: InvoiceLine) -> None:
    extraction = _with(_valid_extraction(), lines=[line], cgst=None, sgst=None, igst=None)

    assert TaxReconciliationRule().evaluate(_context(extraction)) == []


def test_val007_invoice_components_must_match_line_taxes() -> None:
    extraction = _with(_valid_extraction(), sgst=_money("8.00"))

    issues = TaxReconciliationRule().evaluate(_context(extraction))

    assert len(issues) == 1
    assert issues[0].field == "tax_total"
    assert issues[0].evidence == {
        "expected": "18.00",
        "extracted": "17.00",
        "difference": "1.00",
    }


def test_val007_missing_components_count_as_zero() -> None:
    only_cgst_matches = _with(_valid_extraction(), cgst=_money("18.00"), sgst=None, igst=None)
    assert TaxReconciliationRule().evaluate(_context(only_cgst_matches)) == []

    only_cgst_short = _with(_valid_extraction(), cgst=_money("9.00"), sgst=None)
    issues = TaxReconciliationRule().evaluate(_context(only_cgst_short))
    assert len(issues) == 1
    assert issues[0].field == "tax_total"
    assert issues[0].evidence["extracted"] == "9.00"


def test_val007_invoice_level_skipped_without_components_or_line_taxes() -> None:
    rule = TaxReconciliationRule()
    no_components = _with(_valid_extraction(), cgst=None, sgst=None, igst=None)
    assert rule.evaluate(_context(no_components)) == []

    no_line_taxes = _with(_valid_extraction(), lines=[InvoiceLine(description="x")])
    assert rule.evaluate(_context(no_line_taxes)) == []


# --- VAL-008 GrandTotalRule ----------------------------------------------------------------


def test_val008_valid_grand_total_passes() -> None:
    assert GrandTotalRule().evaluate(_context(_valid_extraction())) == []


def test_val008_grand_total_mismatch_is_flagged() -> None:
    extraction = _with(_valid_extraction(), grand_total=_money("117.00"))

    issues = GrandTotalRule().evaluate(_context(extraction))

    assert len(issues) == 1
    assert issues[0].code == "VAL-008"
    assert issues[0].severity == "HIGH"
    assert issues[0].field == "grand_total"
    assert issues[0].evidence == {
        "expected": "118.00",
        "extracted": "117.00",
        "difference": "1.00",
    }


@pytest.mark.parametrize(
    ("grand_total", "expected_issues"),
    [("118.01", 0), ("118.02", 1), ("117.99", 0), ("117.98", 1)],
)
def test_val008_tolerance_boundary(grand_total: str, expected_issues: int) -> None:
    extraction = _with(_valid_extraction(), grand_total=_money(grand_total))

    issues = GrandTotalRule().evaluate(_context(extraction))

    assert len(issues) == expected_issues


def test_val008_missing_tax_components_count_as_zero() -> None:
    extraction = InvoiceExtraction(taxable_value=_money("100.00"), grand_total=_money("100.00"))

    assert GrandTotalRule().evaluate(_context(extraction)) == []


def test_val008_skipped_when_grand_total_or_taxable_missing() -> None:
    rule = GrandTotalRule()
    assert rule.evaluate(_context(_with(_valid_extraction(), grand_total=None))) == []
    assert rule.evaluate(_context(_with(_valid_extraction(), taxable_value=None))) == []


def test_val008_currency_mismatch_is_flagged() -> None:
    cgst = _money("9.00")
    cgst.currency = "USD"  # type: ignore[assignment]  # bypass Literal to test the guard
    extraction = _with(_valid_extraction(), cgst=cgst)

    issues = GrandTotalRule().evaluate(_context(extraction))

    assert len(issues) == 1
    assert issues[0].code == "VAL-008"
    assert issues[0].field == "grand_total"
    assert issues[0].evidence == {"expected": "INR", "extracted": "USD"}


# --- VAL-009 DuplicateCandidateRule ----------------------------------------------------------


def test_val009_no_candidates_no_issues() -> None:
    assert DuplicateCandidateRule().evaluate(_context(_valid_extraction())) == []


def test_val009_candidates_pass_through_unchanged() -> None:
    candidate = DuplicateCandidate(
        document_id="doc-9",
        score=Decimal("0.950"),
        matched_fields=("client_id", "supplier_gstin", "invoice_number"),
        reasons=("same client, supplier GSTIN and invoice number",),
    )
    entry = to_rule_evidence(candidate)
    other_entry: dict[str, Any] = {
        "document_id": "doc-10",
        "score": "0.700",
        "matched_fields": ["invoice_number"],
    }

    issues = DuplicateCandidateRule().evaluate(
        _context(_valid_extraction(), duplicate_candidates=(entry, other_entry))
    )

    assert len(issues) == 2
    assert issues[0].code == "VAL-009"
    assert issues[0].severity == "MEDIUM"
    assert issues[0].field is None
    assert issues[0].message == "Duplicate candidate requires review"
    assert issues[0].evidence == entry
    assert issues[0].evidence is not entry
    assert issues[1].evidence == other_entry


# --- VAL-010 SupportingDocumentRule ------------------------------------------------------------


@pytest.mark.parametrize(
    ("require_supporting_document", "has_supporting_document", "expected_issues"),
    [
        (False, False, 0),
        (False, True, 0),
        (True, True, 0),
        (True, False, 1),
    ],
)
def test_val010_flag_combinations(
    require_supporting_document: bool,
    has_supporting_document: bool,
    expected_issues: int,
) -> None:
    ctx = _context(
        _valid_extraction(),
        require_supporting_document=require_supporting_document,
        has_supporting_document=has_supporting_document,
    )

    issues = SupportingDocumentRule().evaluate(ctx)

    assert len(issues) == expected_issues
    if expected_issues:
        assert issues[0].code == "VAL-010"
        assert issues[0].severity == "MEDIUM"
        assert issues[0].field is None
        assert issues[0].evidence == {}


# --- Engine integration ---------------------------------------------------------------------------


def test_engine_default_ruleset_passes_fully_valid_invoice() -> None:
    registry = RuleRegistry()
    register_all(registry)
    engine = ValidationEngine(registry)

    result = engine.run(_context(_valid_extraction()))

    assert result.passed is True
    assert result.issues == []
    assert result.ruleset_version == "rules/v1"


def test_build_default_engine_passes_fully_valid_invoice() -> None:
    result = build_default_engine().run(_context(_valid_extraction()))

    assert result.passed is True
    assert result.issues == []


def test_engine_flags_missing_fields_and_bad_total() -> None:
    registry = RuleRegistry()
    register_all(registry)
    engine = ValidationEngine(registry)
    extraction = _with(
        _valid_extraction(),
        supplier_name=None,
        invoice_number="  ",
        lines=[],
        grand_total=_money("999.00"),
    )

    result = engine.run(_context(extraction))

    assert result.passed is False
    codes = [issue.code for issue in result.issues]
    assert "VAL-001" in codes
    assert "VAL-008" in codes
    val001_fields = {issue.field for issue in result.issues if issue.code == "VAL-001"}
    assert val001_fields == {"supplier_name", "invoice_number"}
