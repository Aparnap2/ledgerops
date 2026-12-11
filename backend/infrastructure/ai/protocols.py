"""Provider protocols for document classification and extraction (T-2.3).

Providers are synchronous and worker-side: the worker task calls them
directly (no event loop inside the provider), so implementations wrap
blocking SDKs/HTTP without adapter gymnastics.

Failure taxonomy drives Celery behaviour in
``apps.worker.processing_tasks``:

* :class:`ProviderOutputError` — deterministic malformed provider output
  (unparseable JSON, schema-invalid payload, bad fixture). Retrying would
  reproduce the same bytes, so the worker marks the run/document FAILED and
  does not DLQ.
* :class:`ProviderError` — transient provider failure (rate limit, 5xx,
  timeout). The worker lets it propagate so Celery retries with backoff and
  eventually dead-letters.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, runtime_checkable

from contracts.extraction.models import (
    DocumentType,
    EvidencedInvoiceExtraction,
    ExtractionMetadata,
)

__all__ = [
    "ClassificationResult",
    "DocumentExtractor",
    "ExtractionOutput",
    "OCRPage",
    "OCRProvider",
    "OCRResult",
    "ProviderError",
    "ProviderOutputError",
]


class ProviderError(Exception):
    """Transient provider failure; safe to retry (Celery autoretry → DLQ)."""


class ProviderOutputError(ProviderError):
    """Deterministic malformed provider output; must not be retried."""


@dataclass(frozen=True)
class ClassificationResult:
    """Document-type classification with an overall confidence in [0, 1]."""

    document_type: DocumentType
    confidence: Decimal


@dataclass(frozen=True)
class OCRPage:
    """Text extracted from one source page."""

    page_number: int
    text: str


@dataclass(frozen=True)
class OCRResult:
    """Per-page OCR text plus the detected language, when known."""

    pages: list[OCRPage]
    language: str | None = None


@dataclass(frozen=True)
class ExtractionOutput:
    """A validated extraction, its provenance, and overall confidence."""

    extraction: EvidencedInvoiceExtraction
    metadata: ExtractionMetadata
    confidence: Decimal


@runtime_checkable
class DocumentExtractor(Protocol):
    """Classifies a document and extracts evidenced invoice fields."""

    def classify(
        self,
        *,
        filename: str,
        mime_type: str,
        content: bytes,
    ) -> ClassificationResult:
        """Return the document type and classification confidence."""
        ...

    def extract(
        self,
        *,
        document_type: DocumentType,
        filename: str,
        content: bytes,
    ) -> ExtractionOutput:
        """Return the evidenced extraction for a classified document."""
        ...


@runtime_checkable
class OCRProvider(Protocol):
    """Extracts per-page text. Implementation arrives in T-2.4."""

    def extract_text(
        self,
        *,
        content: bytes,
        mime_type: str,
    ) -> OCRResult:
        """Return per-page OCR text for the supplied document bytes."""
        ...
