"""Correction value coercion (T-4.2): pure per-field type validation."""

from typing import Any

import pytest

from backend.application.use_cases.corrections.service import (
    CORRECTABLE_FIELDS,
    coerce_correction_value,
)
from backend.infrastructure.errors import AppError

pytestmark = pytest.mark.unit


def _assert_validation_error(field_name: str, value: Any) -> None:
    with pytest.raises(AppError) as excinfo:
        coerce_correction_value(field_name, value)
    assert excinfo.value.code == "VALIDATION_ERROR"
    assert excinfo.value.status_code == 422


def test_correctable_fields_are_exactly_the_scalar_v1_set() -> None:
    assert CORRECTABLE_FIELDS == (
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


@pytest.mark.parametrize(
    ("field_name", "value", "expected"),
    [
        (
            "grand_total",
            {"amount": "118.00", "currency": "INR"},
            {"amount": "118.00", "currency": "INR"},
        ),
        ("grand_total", {"amount": 118}, {"amount": "118", "currency": "INR"}),
        ("taxable_value", {"amount": "100.00"}, {"amount": "100.00", "currency": "INR"}),
        ("cgst", {"amount": "9.00", "currency": "INR"}, {"amount": "9.00", "currency": "INR"}),
        ("invoice_date", "2026-12-01", "2026-12-01"),
        ("due_date", " 2026-12-31 ", "2026-12-31"),
        ("supplier_name", "  Acme Supplies  ", "Acme Supplies"),
        ("invoice_number", "INV-1001", "INV-1001"),
        ("supplier_gstin", "29ABCDE1234F1Z5", "29ABCDE1234F1Z5"),
        ("currency", "INR", "INR"),
        ("currency", " INR ", "INR"),
    ],
)
def test_coerce_accepts_valid_values(field_name: str, value: Any, expected: Any) -> None:
    assert coerce_correction_value(field_name, value) == expected


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        # Money: floats (binary rounding) and bools are rejected everywhere.
        ("grand_total", {"amount": 118.0, "currency": "INR"}),
        ("grand_total", {"amount": 118.5}),
        ("taxable_value", 100.0),
        ("cgst", {"amount": True, "currency": "INR"}),
        ("grand_total", {"amount": "not-a-number"}),
        ("grand_total", {"amount": "118.00", "currency": "USD"}),
        ("grand_total", {"amount": "118.00", "extra": "nope"}),
        ("grand_total", "118.00"),
        ("grand_total", None),
        # Dates: ISO strings only, canonical form.
        ("invoice_date", 20261201.0),
        ("invoice_date", 20261201),
        ("invoice_date", "2026-13-01"),
        ("invoice_date", "not-a-date"),
        ("invoice_date", "2026/12/01"),
        ("invoice_date", "20261201"),
        ("due_date", None),
        # Strings: stripped, non-blank, bounded, actual strings.
        ("supplier_name", 1.5),
        ("supplier_name", 123),
        ("supplier_name", "   "),
        ("supplier_name", ""),
        ("supplier_name", None),
        ("supplier_name", "x" * 256),
        ("currency", "USD"),
        ("currency", "inr"),
        ("currency", ""),
        # Unknown / non-scalar fields are not correctable in v1.
        ("lines", []),
        ("bogus_field", "anything"),
        ("", "anything"),
    ],
)
def test_coerce_rejects_invalid_values(field_name: str, value: Any) -> None:
    _assert_validation_error(field_name, value)


def test_coerce_string_boundary_length() -> None:
    assert coerce_correction_value("buyer_name", "x" * 255) == "x" * 255
    _assert_validation_error("buyer_name", "x" * 256)
