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
  eventually dead-letters. :class:`ProviderRateLimited` (HTTP 429) and
  :class:`ProviderUnavailable` (HTTP 5xx / transport failure) are the
  retryable specialisations; both carry the HTTP ``status`` when known.
* :class:`ProviderConfigError` — permanent provider/configuration failure
  (3xx/4xx except 429/408, ``content_filter``, missing OCR binaries).
  Retrying reproduces the same failure, so the worker marks the run/document
  FAILED terminally and does not dead-letter.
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
    "ProviderConfigError",
    "ProviderError",
    "ProviderOutputError",
    "ProviderRateLimited",
    "ProviderUnavailable",
]


class ProviderError(Exception):
    """Transient provider failure; safe to retry (Celery autoretry → DLQ).

    ``status`` is the HTTP status code when the failure came from an HTTP
    response, else ``None``. Existing ``ProviderError(message)`` raises keep
    working unchanged (``status`` defaults to ``None``).
    """

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        # Provider-call stats, populated by adapters before raising so the
        # worker can ledger the call even when it fails. ``None`` = unknown.
        self.cost_usd: Decimal | None = None
        self.latency_ms: int | None = None
        self.total_latency_ms: int | None = None
        self.attempts: int | None = None
        self.served_model: str | None = None
        self.tokens_in: int | None = None
        self.tokens_out: int | None = None


class ProviderRateLimited(ProviderError):
    """HTTP 429 from the provider — retryable with backoff."""


class ProviderUnavailable(ProviderError):
    """HTTP 5xx or transport failure from the provider — retryable, then DLQ."""


class ProviderOutputError(ProviderError):
    """Deterministic malformed provider output; must not be retried."""


class ProviderConfigError(ProviderError):
    """Permanent provider/configuration failure; must not be retried."""


def _coerce_decimal(value: object) -> Decimal | None:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or value is None:
        return None
    try:
        return Decimal(str(value))
    except Exception:  # validation helper: any failure is invalid
        return None


def _validate_confidence(value: object, *, required: bool) -> None:
    if value is None:
        if required:
            raise ValueError("confidence is required")
        return
    confidence = _coerce_decimal(value)
    if confidence is None or not confidence.is_finite():
        raise ValueError("confidence must be a finite decimal in [0, 1]")
    if confidence < Decimal("0") or confidence > Decimal("1"):
        raise ValueError("confidence must be in [0, 1]")


def _validate_cost(value: object) -> None:
    if value is None:
        return
    cost = _coerce_decimal(value)
    if cost is None or not cost.is_finite() or cost < Decimal("0"):
        raise ValueError("cost_usd must be a finite decimal >= 0")


def _validate_latency(value: object) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("latency_ms must be an integer >= 0")


def _validate_attempts_tokens(value: object, *, name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0")


@dataclass(frozen=True)
class ClassificationResult:
    """Document-type classification with an overall confidence in [0, 1]."""

    document_type: DocumentType
    confidence: Decimal
    cost_usd: Decimal | None = None
    latency_ms: int | None = None
    served_model: str | None = None
    attempts: int | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None

    def __post_init__(self) -> None:
        _validate_confidence(self.confidence, required=True)
        _validate_cost(self.cost_usd)
        _validate_latency(self.latency_ms)
        _validate_attempts_tokens(self.attempts, name="attempts")
        _validate_attempts_tokens(self.tokens_in, name="tokens_in")
        _validate_attempts_tokens(self.tokens_out, name="tokens_out")


@dataclass(frozen=True)
class OCRTextItem:
    """One positioned text element from a parser with layout output.

    Coordinates are parser-native points (LiteParse: PDF points, origin
    top-left). Only layout-capable parsers populate items; the Tesseract
    adapter leaves them unset. Coordinates are evidence metadata, never
    financial values.
    """

    text: str
    x: float
    y: float
    width: float
    height: float
    confidence: float | None = None


@dataclass(frozen=True)
class OCRPage:
    """Text extracted from one source page."""

    page_number: int
    text: str
    items: tuple[OCRTextItem, ...] | None = None


@dataclass(frozen=True)
class OCRResult:
    """Per-page OCR text plus the detected language, when known.

    ``parser_name``/``parser_version``/``output_sha256`` carry parser
    provenance when the implementation provides it (LiteParse spike);
    existing providers leave them None.
    """

    pages: list[OCRPage]
    language: str | None = None
    parser_name: str | None = None
    parser_version: str | None = None
    parser_backend: str | None = None
    output_sha256: str | None = None


@dataclass(frozen=True)
class ExtractionOutput:
    """A validated extraction, its provenance, and overall confidence.

    Gate V: live providers (OpenRouter) additionally populate ``cost_usd``
    and ``latency_ms`` when the provider reports them; offline providers
    such as the stub leave both ``None`` (the defaults keep every existing
    construction working unchanged).
    """

    extraction: EvidencedInvoiceExtraction
    metadata: ExtractionMetadata
    confidence: Decimal
    cost_usd: Decimal | None = None
    latency_ms: int | None = None
    served_model: str | None = None
    attempts: int | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None

    def __post_init__(self) -> None:
        _validate_confidence(self.confidence, required=False)
        _validate_cost(self.cost_usd)
        _validate_latency(self.latency_ms)
        _validate_attempts_tokens(self.attempts, name="attempts")
        _validate_attempts_tokens(self.tokens_in, name="tokens_in")
        _validate_attempts_tokens(self.tokens_out, name="tokens_out")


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
