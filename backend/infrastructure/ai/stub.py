"""Deterministic fixture-backed ``DocumentExtractor`` for tests/local dev.

Fixtures are keyed by the SHA-256 hex digest of the document content, so a
test controls provider behaviour purely by choosing the uploaded bytes plus
a fixtures file (``settings.extraction_fixture_path``). Fixture shape::

    {"<sha256hex>": {"document_type": "PURCHASE_INVOICE",
                      "confidence": "0.95",
                      "extraction_json": "<raw JSON for EvidencedInvoiceExtraction>"}}
    {"<sha256hex>": {"malformed": true}}   # deterministic provider-output failure

Missing content classifies as UNKNOWN/0 (the worker then parks the document
in REVIEW_REQUIRED rather than guessing). Malformed fixtures and invalid
``extraction_json`` raise :class:`ProviderOutputError`.
"""

import hashlib
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from contracts.extraction.models import (
    SCHEMA_VERSION,
    DocumentType,
    EvidencedInvoiceExtraction,
    ExtractionMetadata,
)
from pydantic import ValidationError

from backend.infrastructure.ai.protocols import (
    ClassificationResult,
    ExtractionOutput,
    ProviderOutputError,
)
from backend.infrastructure.config import Settings

__all__ = [
    "StubExtractor",
    "extractor_from_settings",
    "load_stub_extractor",
]


def _evidenced_confidences(extraction: EvidencedInvoiceExtraction) -> list[Decimal]:
    """Every non-None per-field confidence carried by an extraction."""
    confidences: list[Decimal] = []
    for field_name in EvidencedInvoiceExtraction.model_fields:
        evidence = getattr(extraction, field_name, None)
        confidence = getattr(evidence, "confidence", None)
        if isinstance(confidence, Decimal):
            confidences.append(confidence)
    return confidences


def _fixture_confidence(fixture: dict[str, Any]) -> Decimal:
    raw = fixture.get("confidence")
    if raw is None:
        return Decimal("0")
    try:
        return Decimal(str(raw))
    except InvalidOperation as exc:
        raise ProviderOutputError(
            f"stub fixture confidence {raw!r} is not a decimal number"
        ) from exc


class StubExtractor:
    """``DocumentExtractor`` driven entirely by caller-supplied fixtures."""

    def __init__(self, fixtures: dict[str, dict[str, Any]]) -> None:
        self._fixtures = fixtures

    def _fixture_for(self, content: bytes) -> dict[str, Any] | None:
        return self._fixtures.get(hashlib.sha256(content).hexdigest())

    def classify(self, *, filename: str, mime_type: str, content: bytes) -> ClassificationResult:
        # filename/mime_type are part of the protocol; the stub keys purely
        # on content hash.
        fixture = self._fixture_for(content)
        if fixture is None:
            return ClassificationResult(DocumentType.UNKNOWN, Decimal("0"))
        if fixture.get("malformed"):
            raise ProviderOutputError("stub fixture is marked malformed")
        raw_type = fixture.get("document_type")
        if raw_type is None:
            return ClassificationResult(DocumentType.UNKNOWN, Decimal("0"))
        try:
            document_type = DocumentType(str(raw_type))
        except ValueError as exc:
            raise ProviderOutputError(
                f"stub fixture has unknown document_type {raw_type!r}"
            ) from exc
        return ClassificationResult(document_type, _fixture_confidence(fixture))

    def extract(
        self, *, document_type: DocumentType, filename: str, content: bytes
    ) -> ExtractionOutput:
        fixture_digest = hashlib.sha256(content).hexdigest()
        fixture = self._fixtures.get(fixture_digest)
        if fixture is None:
            raise ProviderOutputError(f"no stub fixture for content sha256 {fixture_digest}")
        if fixture.get("malformed"):
            raise ProviderOutputError("stub fixture is marked malformed")
        raw_json = fixture.get("extraction_json")
        if not isinstance(raw_json, str):
            raise ProviderOutputError("stub fixture is missing extraction_json (raw JSON string)")
        try:
            extraction = EvidencedInvoiceExtraction.model_validate_json(raw_json)
        except ValidationError as exc:
            raise ProviderOutputError(
                f"stub extraction_json failed schema validation: {exc}"
            ) from exc
        if fixture.get("confidence") is not None:
            confidence = _fixture_confidence(fixture)
        else:
            evidenced = _evidenced_confidences(extraction)
            confidence = min(evidenced) if evidenced else Decimal("0")
        metadata = ExtractionMetadata(
            provider="stub",
            model_name="stub-fixture-v1",
            prompt_version="stub-v1",
            schema_version=SCHEMA_VERSION,
        )
        return ExtractionOutput(extraction=extraction, metadata=metadata, confidence=confidence)


def load_stub_extractor(path: str | Path) -> StubExtractor:
    """Build a :class:`StubExtractor` from a JSON fixtures file.

    The file must be a JSON object keyed by content SHA-256 hex digest.
    ``OSError`` (missing/unreadable file) and ``json.JSONDecodeError``
    propagate to the caller.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ProviderOutputError(
            f"stub fixtures file {path} must contain a JSON object keyed by sha256"
        )
    fixtures: dict[str, dict[str, Any]] = {}
    for key, value in data.items():
        if not isinstance(value, dict):
            raise ProviderOutputError(f"stub fixture for {key} in {path} must be a JSON object")
        fixtures[str(key)] = value
    return StubExtractor(fixtures)


def extractor_from_settings(settings: Settings) -> StubExtractor:
    """Load fixtures from ``settings.extraction_fixture_path`` when set."""
    if settings.extraction_fixture_path:
        return load_stub_extractor(settings.extraction_fixture_path)
    return StubExtractor({})
