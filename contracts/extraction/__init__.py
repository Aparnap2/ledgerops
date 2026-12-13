"""Extraction contracts (T-2.1): frozen public API, re-exported from models.

The committed JSON Schema artifact is ``schema.json`` in this package: one
object keyed by model name (``InvoiceExtraction`` /
``EvidencedInvoiceExtraction``), generated from ``model_json_schema()``.
See ``models.py`` for the full contract notes.
"""

from .models import (
    SCHEMA_VERSION,
    BBox,
    DocumentType,
    EvidencedInvoiceExtraction,
    ExtractionMetadata,
    FieldEvidence,
    InvoiceExtraction,
    InvoiceLine,
    Money,
    StrictDecimal,
    ValidationIssue,
    ValidationResult,
)

__all__ = [
    "SCHEMA_VERSION",
    "BBox",
    "DocumentType",
    "EvidencedInvoiceExtraction",
    "ExtractionMetadata",
    "FieldEvidence",
    "InvoiceExtraction",
    "InvoiceLine",
    "Money",
    "StrictDecimal",
    "ValidationIssue",
    "ValidationResult",
]
