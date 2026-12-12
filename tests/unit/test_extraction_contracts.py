"""Contract tests for contracts.extraction (T-2.1)."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from contracts.extraction import (
    SCHEMA_VERSION,
    BBox,
    DocumentType,
    EvidencedInvoiceExtraction,
    ExtractionMetadata,
    FieldEvidence,
    InvoiceExtraction,
    InvoiceLine,
    Money,
    ValidationIssue,
    ValidationResult,
)
from pydantic import BaseModel, ValidationError

pytestmark = pytest.mark.unit

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "contracts" / "extraction" / "schema.json"


def _generated_schema() -> dict[str, Any]:
    """Regenerate the committed schema document exactly as it was produced."""
    return {
        "InvoiceExtraction": InvoiceExtraction.model_json_schema(),
        "EvidencedInvoiceExtraction": EvidencedInvoiceExtraction.model_json_schema(),
    }


# ---------------------------------------------------------------------------
# DocumentType
# ---------------------------------------------------------------------------


def test_document_type_member_set() -> None:
    assert {member.name for member in DocumentType} == {
        "PURCHASE_INVOICE",
        "SALES_INVOICE",
        "CREDIT_NOTE",
        "DEBIT_NOTE",
        "RECEIPT",
        "BANK_STATEMENT",
        "OTHER",
        "UNKNOWN",
    }
    assert {member.value for member in DocumentType} == {member.name for member in DocumentType}
    assert len(DocumentType) == 8


# ---------------------------------------------------------------------------
# Money / StrictDecimal
# ---------------------------------------------------------------------------


def test_money_defaults_to_inr() -> None:
    assert Money(amount=Decimal("10.00")).currency == "INR"
    assert Money(amount="10.00").amount == Decimal("10.00")


@pytest.mark.parametrize(
    "bad_amount",
    [1.5, 0.0, -2.25, True, False],
    ids=["float", "float-zero", "float-negative", "bool-true", "bool-false"],
)
def test_money_rejects_float_and_bool_amounts(bad_amount: object) -> None:
    with pytest.raises(ValidationError):
        Money(amount=bad_amount)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("123.45", Decimal("123.45")),
        ("18", Decimal("18")),
        ("0.18", Decimal("0.18")),
        (10, Decimal("10")),
        (0, Decimal("0")),
        (Decimal("99.99"), Decimal("99.99")),
    ],
)
def test_strict_decimal_accepts_string_int_and_decimal(raw: object, expected: Decimal) -> None:
    assert Money(amount=raw).amount == expected


def test_money_rejects_non_inr_currency() -> None:
    with pytest.raises(ValidationError):
        Money(amount="1.00", currency="USD")


def test_invoice_extraction_rejects_non_inr_currency() -> None:
    with pytest.raises(ValidationError):
        InvoiceExtraction(currency="USD")


def test_nested_money_float_rejected() -> None:
    with pytest.raises(ValidationError):
        InvoiceExtraction.model_validate({"grand_total": {"amount": 100.5}})
    with pytest.raises(ValidationError):
        InvoiceLine.model_validate({"unit_price": {"amount": 9.99}})


# ---------------------------------------------------------------------------
# InvoiceLine / InvoiceExtraction defaults & strict decimals
# ---------------------------------------------------------------------------


def test_invoice_extraction_absent_fields_are_none() -> None:
    extraction = InvoiceExtraction()
    assert extraction.supplier_name is None
    assert extraction.supplier_gstin is None
    assert extraction.buyer_name is None
    assert extraction.buyer_gstin is None
    assert extraction.invoice_number is None
    assert extraction.invoice_date is None
    assert extraction.due_date is None
    assert extraction.taxable_value is None
    assert extraction.cgst is None
    assert extraction.sgst is None
    assert extraction.igst is None
    assert extraction.grand_total is None
    assert extraction.currency == "INR"
    assert extraction.lines == []


def test_invoice_line_absent_fields_are_none() -> None:
    line = InvoiceLine()
    assert line.description is None
    assert line.hsn_sac is None
    assert line.quantity is None
    assert line.unit_price is None
    assert line.taxable_value is None
    assert line.tax_rate is None
    assert line.tax_amount is None
    assert line.total_amount is None


@pytest.mark.parametrize(
    "kwargs",
    [{"quantity": 1.5}, {"tax_rate": 0.18}, {"quantity": True}, {"tax_rate": False}],
    ids=["quantity-float", "tax_rate-float", "quantity-bool", "tax_rate-bool"],
)
def test_invoice_line_rejects_float_quantity_and_tax_rate(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        InvoiceLine(**kwargs)


def test_invoice_line_accepts_decimal_strings() -> None:
    line = InvoiceLine(quantity="2.5", tax_rate="18")
    assert line.quantity == Decimal("2.5")
    assert line.tax_rate == Decimal("18")


def test_full_invoice_extraction_round_trip() -> None:
    extraction = InvoiceExtraction(
        supplier_name="Acme Suppliers Pvt Ltd",
        supplier_gstin="29ABCDE1234F1Z5",
        buyer_name="Buyer Co",
        invoice_number="INV-001",
        grand_total=Money(amount="1180.00"),
        lines=[InvoiceLine(description="Widgets", quantity="10", tax_rate="18")],
    )
    assert extraction.lines[0].quantity == Decimal("10")
    dumped = extraction.model_dump(mode="json")
    assert dumped["grand_total"]["amount"] == "1180.00"
    assert InvoiceExtraction.model_validate(dumped) == extraction


# ---------------------------------------------------------------------------
# ValidationIssue / ValidationResult
# ---------------------------------------------------------------------------


def test_validation_issue_defaults() -> None:
    issue = ValidationIssue(code="GSTIN_INVALID", severity="HIGH", message="bad gstin")
    assert issue.field is None
    assert issue.evidence == {}


@pytest.mark.parametrize("severity", ["LOW", "MEDIUM", "HIGH", "CRITICAL"])
def test_validation_issue_accepts_all_severities(severity: str) -> None:
    issue = ValidationIssue(code="X", severity=severity, message="m")
    assert issue.severity == severity


def test_validation_issue_rejects_unknown_severity() -> None:
    with pytest.raises(ValidationError):
        ValidationIssue(code="X", severity="BLOCKER", message="m")


def test_validation_result_defaults() -> None:
    result = ValidationResult(passed=True, ruleset_version="rules/v1")
    assert result.issues == []


# ---------------------------------------------------------------------------
# BBox / FieldEvidence
# ---------------------------------------------------------------------------


def test_bbox_accepts_decimal_strings_and_zero() -> None:
    bbox = BBox(x0="0", y0="0.0", x1="100.5", y1=200)
    assert bbox.x1 == Decimal("100.5")
    assert bbox.y1 == Decimal("200")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"x0": "-1", "y0": "0", "x1": "1", "y1": "1"},
        {"x0": "0", "y0": "0", "x1": "1", "y1": "-0.01"},
    ],
    ids=["negative-x0", "negative-y1"],
)
def test_bbox_rejects_negative_coordinates(kwargs: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        BBox(**kwargs)


def test_bbox_rejects_float_coordinates() -> None:
    with pytest.raises(ValidationError):
        BBox(x0=0.5, y0="0", x1="1", y1="1")


def test_field_evidence_absent_defaults_are_none() -> None:
    evidence: FieldEvidence[str] = FieldEvidence()
    assert evidence.value is None
    assert evidence.page is None
    assert evidence.source_text is None
    assert evidence.bbox is None
    assert evidence.confidence is None


@pytest.mark.parametrize(
    "raw,expected",
    [("0", Decimal("0")), ("1", Decimal("1")), ("0.5", Decimal("0.5"))],
)
def test_field_evidence_confidence_bounds_accepted(raw: str, expected: Decimal) -> None:
    evidence: FieldEvidence[str] = FieldEvidence(confidence=raw)
    assert evidence.confidence == expected


@pytest.mark.parametrize(
    "raw",
    ["1.0001", "1.5", "2", "-0.1", "-1"],
    ids=["just-above-1", "above-1", "two", "below-0", "negative-one"],
)
def test_field_evidence_confidence_out_of_bounds_rejected(raw: str) -> None:
    with pytest.raises(ValidationError):
        FieldEvidence[str](confidence=raw)


@pytest.mark.parametrize(
    "bad_confidence",
    [0.5, 1.0, True],
    ids=["float", "float-one", "bool"],
)
def test_field_evidence_rejects_float_confidence(bad_confidence: object) -> None:
    with pytest.raises(ValidationError):
        FieldEvidence[str](confidence=bad_confidence)


@pytest.mark.parametrize("bad_page", [0, -1], ids=["zero", "negative"])
def test_field_evidence_page_must_be_at_least_1(bad_page: int) -> None:
    with pytest.raises(ValidationError):
        FieldEvidence[str](page=bad_page)


def test_field_evidence_with_bbox() -> None:
    evidence: FieldEvidence[str] = FieldEvidence(
        value="Acme",
        page=2,
        source_text="Acme Suppliers",
        bbox=BBox(x0="1", y0="2", x1="3", y1="4"),
        confidence="0.95",
    )
    assert evidence.value == "Acme"
    assert evidence.page == 2
    assert evidence.bbox is not None and evidence.bbox.x1 == Decimal("3")


# ---------------------------------------------------------------------------
# EvidencedInvoiceExtraction / ExtractionMetadata
# ---------------------------------------------------------------------------


def test_evidenced_extraction_absent_fields_are_empty_evidence() -> None:
    evidenced = EvidencedInvoiceExtraction()
    assert evidenced.supplier_name.value is None
    assert evidenced.supplier_gstin.value is None
    assert evidenced.buyer_name.value is None
    assert evidenced.buyer_gstin.value is None
    assert evidenced.invoice_number.value is None
    assert evidenced.invoice_date.value is None
    assert evidenced.due_date.value is None
    assert evidenced.taxable_value.value is None
    assert evidenced.cgst.value is None
    assert evidenced.sgst.value is None
    assert evidenced.igst.value is None
    assert evidenced.grand_total.value is None
    assert evidenced.lines == []


def test_evidenced_extraction_currency_defaults_to_inr_envelope() -> None:
    assert EvidencedInvoiceExtraction().currency.value == "INR"


def test_evidenced_extraction_default_envelopes_are_not_shared() -> None:
    first = EvidencedInvoiceExtraction()
    second = EvidencedInvoiceExtraction()
    assert first.supplier_name is not second.supplier_name
    assert first.grand_total is not second.grand_total


def test_evidenced_extraction_carries_values() -> None:
    evidenced = EvidencedInvoiceExtraction(
        supplier_name=FieldEvidence(value="Acme", page=1, confidence="0.9"),
        grand_total=FieldEvidence(value=Money(amount="118.00"), page=1),
        lines=[InvoiceLine(description="Widgets")],
    )
    assert evidenced.supplier_name.value == "Acme"
    assert evidenced.grand_total.value is not None
    assert evidenced.grand_total.value.amount == Decimal("118.00")
    assert evidenced.lines[0].description == "Widgets"


def test_evidenced_extraction_rejects_float_confidence_and_money() -> None:
    with pytest.raises(ValidationError):
        EvidencedInvoiceExtraction.model_validate(
            {"supplier_name": {"value": "Acme", "confidence": 0.5}}
        )
    with pytest.raises(ValidationError):
        EvidencedInvoiceExtraction.model_validate({"grand_total": {"value": {"amount": 10.5}}})


def test_extraction_metadata_defaults() -> None:
    metadata = ExtractionMetadata(provider="stub")
    assert metadata.model_name is None
    assert metadata.prompt_version is None
    assert metadata.schema_version == "extraction/v1"
    assert SCHEMA_VERSION == "extraction/v1"
    assert metadata.schema_version == SCHEMA_VERSION


# ---------------------------------------------------------------------------
# extra="forbid" on every model
# ---------------------------------------------------------------------------

_EXTRA_FORBIDDEN_CASES: list[tuple[str, type[BaseModel], dict[str, Any]]] = [
    ("Money", Money, {"amount": "1.00"}),
    ("InvoiceLine", InvoiceLine, {}),
    ("InvoiceExtraction", InvoiceExtraction, {}),
    (
        "ValidationIssue",
        ValidationIssue,
        {"code": "X", "severity": "LOW", "message": "m"},
    ),
    (
        "ValidationResult",
        ValidationResult,
        {"passed": True, "ruleset_version": "rules/v1"},
    ),
    ("FieldEvidence", FieldEvidence, {}),
    ("BBox", BBox, {"x0": "0", "y0": "0", "x1": "1", "y1": "1"}),
    ("EvidencedInvoiceExtraction", EvidencedInvoiceExtraction, {}),
    ("ExtractionMetadata", ExtractionMetadata, {"provider": "stub"}),
]


@pytest.mark.parametrize(
    "model,payload",
    [(model, payload) for _name, model, payload in _EXTRA_FORBIDDEN_CASES],
    ids=[name for name, _model, _payload in _EXTRA_FORBIDDEN_CASES],
)
def test_unknown_keys_rejected_on_every_model(
    model: type[BaseModel], payload: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate({**payload, "unexpected_field": 1})


def test_unknown_keys_rejected_nested() -> None:
    with pytest.raises(ValidationError):
        InvoiceExtraction.model_validate({"lines": [{"unexpected_field": 1}]})
    with pytest.raises(ValidationError):
        InvoiceExtraction.model_validate({"grand_total": {"amount": "1.00", "unexpected_field": 1}})
    with pytest.raises(ValidationError):
        EvidencedInvoiceExtraction.model_validate(
            {"supplier_name": {"value": "Acme", "unexpected_field": 1}}
        )


# ---------------------------------------------------------------------------
# Committed JSON Schema artifact
# ---------------------------------------------------------------------------


def test_committed_schema_json_equals_generated_schema() -> None:
    assert SCHEMA_PATH.is_file(), f"missing committed schema artifact: {SCHEMA_PATH}"
    committed = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert committed == _generated_schema()


def test_schema_json_is_keyed_by_model_name() -> None:
    committed = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert set(committed) == {"InvoiceExtraction", "EvidencedInvoiceExtraction"}
    for doc in committed.values():
        assert doc["type"] == "object"
        assert doc["additionalProperties"] is False  # extra="forbid" surfaces
