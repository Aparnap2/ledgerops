"""Frozen extraction contracts (spec §4.2/§4.3, task T-2.1).

These models are the public contract between document extraction providers
and downstream validation/review. They intentionally carry no behaviour:
absent fields are ``None``, never guessed values.

Schema artifact: ``contracts/extraction/schema.json`` is a *single* JSON
document keyed by model name::

    {"EvidencedInvoiceExtraction": {...}, "InvoiceExtraction": {...}}

where each value is that model's ``model_json_schema()`` output. A unit test
regenerates both schemas and asserts equality with the committed file, so
the artifact cannot drift from the models.

Ambiguities in the spec resolved here (see also the T-2.1 report):

- ``Money.currency`` and ``InvoiceExtraction.currency`` are
  ``Literal["INR"]`` defaulting to ``"INR"`` (spec §4.2 typed them ``str``).
- ``ValidationIssue.severity`` is ``Literal["LOW", "MEDIUM", "HIGH",
  "CRITICAL"]`` (spec §4.2 typed it ``str``); ``evidence`` is
  ``dict[str, Any]`` defaulting to ``{}``.
- ``EvidencedInvoiceExtraction`` mirrors every scalar/money/date field of
  ``InvoiceExtraction`` as a non-optional ``FieldEvidence[...]`` wrapper
  defaulting to an empty evidence envelope (``value=None``); its evidenced
  ``currency`` defaults to an envelope carrying ``"INR"`` to preserve the
  plain model's default. ``lines`` stays ``list[InvoiceLine]``.
- ``BBox`` coordinates are required and ``>= 0``; no ordering constraint
  (``x1 >= x0``) is invented beyond the task spec.
- ``ExtractionMetadata`` is a standalone model (not embedded in
  ``EvidencedInvoiceExtraction``), as the deliverable list specifies it
  separately.
"""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

SCHEMA_VERSION = "extraction/v1"
"""Version of the extraction schema; bump when ``schema.json`` changes shape."""


def _reject_float_or_bool(value: object) -> object:
    """Reject ``float``/``bool`` inputs before Pydantic coerces to Decimal.

    Pydantic would otherwise accept binary floating point, silently embedding
    binary rounding into money. Ints, decimal strings and ``Decimal``
    instances pass through to the Decimal validator unchanged.
    """
    if value is None:
        return value
    if isinstance(value, (bool, float)):
        raise ValueError("must be a Decimal, int or decimal string, not float/bool")
    return value


StrictDecimal = Annotated[Decimal, BeforeValidator(_reject_float_or_bool)]
"""A Decimal that refuses binary floating point (and bool) at the boundary."""


class DocumentType(StrEnum):
    """Classification of an extracted document."""

    PURCHASE_INVOICE = "PURCHASE_INVOICE"
    SALES_INVOICE = "SALES_INVOICE"
    CREDIT_NOTE = "CREDIT_NOTE"
    DEBIT_NOTE = "DEBIT_NOTE"
    RECEIPT = "RECEIPT"
    BANK_STATEMENT = "BANK_STATEMENT"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


class Money(BaseModel):
    """A monetary amount. INR only in this contracts version."""

    model_config = ConfigDict(extra="forbid")

    amount: StrictDecimal
    currency: Literal["INR"] = "INR"


class InvoiceLine(BaseModel):
    """One line item on an invoice; every field may be absent."""

    model_config = ConfigDict(extra="forbid")

    description: str | None = None
    hsn_sac: str | None = None
    quantity: StrictDecimal | None = None
    unit_price: Money | None = None
    taxable_value: Money | None = None
    tax_rate: StrictDecimal | None = None
    tax_amount: Money | None = None
    total_amount: Money | None = None


class InvoiceExtraction(BaseModel):
    """Plain extracted invoice values (spec §4.2). Absent fields are None."""

    model_config = ConfigDict(extra="forbid")

    supplier_name: str | None = None
    supplier_gstin: str | None = None
    buyer_name: str | None = None
    buyer_gstin: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    currency: Literal["INR"] = "INR"
    taxable_value: Money | None = None
    cgst: Money | None = None
    sgst: Money | None = None
    igst: Money | None = None
    grand_total: Money | None = None
    lines: list[InvoiceLine] = Field(default_factory=list, max_length=500)


class ValidationIssue(BaseModel):
    """A single deterministic-validation finding."""

    model_config = ConfigDict(extra="forbid")

    code: str
    severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    field: str | None = None
    message: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class ValidationResult(BaseModel):
    """Outcome of running a ruleset over an extraction."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    ruleset_version: str


class BBox(BaseModel):
    """Axis-aligned bounding box in source-page coordinates (all >= 0)."""

    model_config = ConfigDict(extra="forbid")

    x0: StrictDecimal = Field(ge=Decimal("0"))
    y0: StrictDecimal = Field(ge=Decimal("0"))
    x1: StrictDecimal = Field(ge=Decimal("0"))
    y1: StrictDecimal = Field(ge=Decimal("0"))


class FieldEvidence[T](BaseModel):
    """Per-field extraction evidence (spec §4.3): value plus provenance."""

    model_config = ConfigDict(extra="forbid")

    value: T | None = None
    page: int | None = Field(default=None, ge=1)
    source_text: str | None = None
    bbox: BBox | None = None
    confidence: StrictDecimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("1"))


def _empty_str_evidence() -> FieldEvidence[str]:
    return FieldEvidence[str]()


def _empty_date_evidence() -> FieldEvidence[date]:
    return FieldEvidence[date]()


def _empty_money_evidence() -> FieldEvidence[Money]:
    return FieldEvidence[Money]()


def _inr_currency_evidence() -> FieldEvidence[Literal["INR"]]:
    return FieldEvidence[Literal["INR"]](value="INR")


class EvidencedInvoiceExtraction(BaseModel):
    """``InvoiceExtraction`` scalars/Money/dates wrapped in ``FieldEvidence``.

    ``lines`` remains a plain ``list[InvoiceLine]`` (line-level evidence is
    not part of this contract version).
    """

    model_config = ConfigDict(extra="forbid")

    supplier_name: FieldEvidence[str] = Field(default_factory=_empty_str_evidence)
    supplier_gstin: FieldEvidence[str] = Field(default_factory=_empty_str_evidence)
    buyer_name: FieldEvidence[str] = Field(default_factory=_empty_str_evidence)
    buyer_gstin: FieldEvidence[str] = Field(default_factory=_empty_str_evidence)
    invoice_number: FieldEvidence[str] = Field(default_factory=_empty_str_evidence)
    invoice_date: FieldEvidence[date] = Field(default_factory=_empty_date_evidence)
    due_date: FieldEvidence[date] = Field(default_factory=_empty_date_evidence)
    currency: FieldEvidence[Literal["INR"]] = Field(default_factory=_inr_currency_evidence)
    taxable_value: FieldEvidence[Money] = Field(default_factory=_empty_money_evidence)
    cgst: FieldEvidence[Money] = Field(default_factory=_empty_money_evidence)
    sgst: FieldEvidence[Money] = Field(default_factory=_empty_money_evidence)
    igst: FieldEvidence[Money] = Field(default_factory=_empty_money_evidence)
    grand_total: FieldEvidence[Money] = Field(default_factory=_empty_money_evidence)
    lines: list[InvoiceLine] = Field(default_factory=list, max_length=500)


class ExtractionMetadata(BaseModel):
    """Provenance of an extraction run (provider, model, prompt, schema)."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    model_name: str | None = None
    prompt_version: str | None = None
    schema_version: str = SCHEMA_VERSION
    # OCR provenance (LiteParse spike): which parser produced the text the
    # extraction was based on. Null for stub/vision paths.
    ocr_parser: str | None = None
    ocr_parser_version: str | None = None
    ocr_backend: str | None = None
    ocr_output_sha256: str | None = None
