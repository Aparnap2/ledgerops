"""Gate V OpenRouter adapter (T-2.5): MockTransport, no network, no real key.

The handler switches on the "classify"/"extract" prompt marker in the
request body and replies with the hand-authored synthetic cassettes under
``tests/fixtures/cassettes/openrouter/`` (fake ids, fake model).
"""

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from contracts.extraction.models import (
    SCHEMA_VERSION,
    DocumentType,
    EvidencedInvoiceExtraction,
    ExtractionMetadata,
)

from backend.infrastructure.ai.openrouter import OpenRouterExtractor
from backend.infrastructure.ai.protocols import (
    ExtractionOutput,
    OCRPage,
    OCRResult,
    ProviderError,
    ProviderOutputError,
    ProviderUnavailable,
)

pytestmark = pytest.mark.unit

_CASSETTE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "cassettes" / "openrouter"
_MODEL = "test/model-v1"
_PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-png-bytes"
_PDF_BYTES = b"%PDF-1.7 fake-pdf-bytes"


def _cassette(name: str) -> dict[str, Any]:
    data: Any = json.loads((_CASSETTE_DIR / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _completion(content: str) -> dict[str, Any]:
    """Synthetic chat-completion body carrying ``content`` as the message."""
    return {
        "id": "chatcmpl-fake-test-0001",
        "model": "fake-model-for-cassette",
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20, "cost": 0.00123},
    }


def _request_json(request: httpx.Request) -> dict[str, Any]:
    data: Any = json.loads(request.content.decode("utf-8"))
    assert isinstance(data, dict)
    return data


def _prompt_text(payload: dict[str, Any]) -> str:
    parts = payload["messages"][0]["content"]
    return "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))


def _image_urls(payload: dict[str, Any]) -> list[str]:
    parts = payload["messages"][0]["content"]
    urls: list[str] = []
    for part in parts:
        if isinstance(part, dict) and part.get("type") == "image_url":
            urls.append(str(part["image_url"]["url"]))
    return urls


def _switching_responder(request: httpx.Request) -> httpx.Response:
    """Reply from the cassettes, switching on the prompt marker word."""
    text = _prompt_text(_request_json(request)).lower()
    if "classify" in text:
        return httpx.Response(200, json=_cassette("classify.json"))
    if "extract" in text:
        return httpx.Response(200, json=_cassette("extract.json"))
    raise AssertionError(f"prompt carried neither marker: {text[:120]!r}")


class _FakeOCRProvider:
    """OCRProvider stub returning fixed pages and recording its calls."""

    def __init__(self, pages: list[tuple[int, str]]) -> None:
        self._pages = pages
        self.calls: list[tuple[bytes, str]] = []

    def extract_text(self, *, content: bytes, mime_type: str) -> OCRResult:
        self.calls.append((content, mime_type))
        return OCRResult(
            pages=[OCRPage(page_number=number, text=text) for number, text in self._pages],
            language="english",
        )


class _Harness:
    """MockTransport wiring with ``unittest.mock`` call counting."""

    def __init__(self, responder: Callable[[httpx.Request], httpx.Response]) -> None:
        self._responder = responder
        self.requests: list[httpx.Request] = []
        self.handler = Mock(side_effect=self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._responder(request)

    @property
    def attempts(self) -> int:
        return int(self.handler.call_count)

    def extractor(self, **overrides: Any) -> OpenRouterExtractor:
        kwargs: dict[str, Any] = {
            "api_key": "test-key-not-real",
            "model": _MODEL,
            "http_client": httpx.Client(transport=httpx.MockTransport(self.handler)),
            "backoff_base_seconds": 0.01,
        }
        kwargs.update(overrides)
        result: OpenRouterExtractor = OpenRouterExtractor(**kwargs)
        return result

    def last_payload(self) -> dict[str, Any]:
        return _request_json(self.requests[-1])


def test_extraction_output_cost_and_latency_default_to_none() -> None:
    output = ExtractionOutput(
        extraction=EvidencedInvoiceExtraction(),
        metadata=ExtractionMetadata(provider="stub"),
        confidence=Decimal("0"),
    )
    assert output.cost_usd is None
    assert output.latency_ms is None


def test_classify_image_uses_vision_message_and_parses_result() -> None:
    harness = _Harness(_switching_responder)
    result = harness.extractor().classify(
        filename="invoice.png",
        mime_type="image/png",
        content=_PNG_BYTES,
    )
    assert result.document_type is DocumentType.PURCHASE_INVOICE
    assert result.confidence == Decimal("0.95")

    payload = harness.last_payload()
    assert payload["model"] == _MODEL
    assert payload["temperature"] == 0
    assert payload["response_format"] == {"type": "json_object"}
    assert "classify" in _prompt_text(payload)
    urls = _image_urls(payload)
    assert len(urls) == 1
    assert urls[0].startswith("data:image/png;base64,")
    request = harness.requests[-1]
    assert str(request.url).endswith("/chat/completions")
    assert request.headers["authorization"] == "Bearer test-key-not-real"


def test_classify_pdf_uses_ocr_provider_text() -> None:
    ocr = _FakeOCRProvider([(1, "OCR-MARKER supplier block page one")])
    harness = _Harness(_switching_responder)
    result = harness.extractor(ocr_provider=ocr).classify(
        filename="invoice.pdf",
        mime_type="application/pdf",
        content=_PDF_BYTES,
    )
    assert result.document_type is DocumentType.PURCHASE_INVOICE
    assert ocr.calls == [(_PDF_BYTES, "application/pdf")]
    assert "OCR-MARKER supplier block page one" in _prompt_text(harness.last_payload())
    assert _image_urls(harness.last_payload()) == []


def test_classify_strips_code_fences() -> None:
    content = '```json\n{"document_type": "RECEIPT", "confidence": "0.80"}\n```'
    harness = _Harness(lambda request: httpx.Response(200, json=_completion(content)))
    result = harness.extractor().classify(
        filename="receipt.png",
        mime_type="image/png",
        content=_PNG_BYTES,
    )
    assert result.document_type is DocumentType.RECEIPT
    assert result.confidence == Decimal("0.80")


def test_extract_happy_path_validates_evidenced_model_and_metadata() -> None:
    harness = _Harness(_switching_responder)
    output = harness.extractor().extract(
        document_type=DocumentType.PURCHASE_INVOICE,
        filename="invoice.png",
        content=_PNG_BYTES,
    )
    extraction = output.extraction
    assert extraction.supplier_name.value == "Acme Supplies Pvt Ltd"
    assert extraction.invoice_number.value == "INV-1001"
    grand_total = extraction.grand_total.value
    assert grand_total is not None
    assert grand_total.amount == Decimal("118.00")
    assert grand_total.currency == "INR"
    assert extraction.lines[0].description == "Widget pack"

    assert output.metadata.provider == "openrouter"
    assert output.metadata.model_name == _MODEL
    assert output.metadata.prompt_version == "openrouter-v1"
    assert output.metadata.schema_version == SCHEMA_VERSION
    assert output.cost_usd == Decimal("0.00123")
    assert isinstance(output.latency_ms, int)
    assert output.latency_ms >= 0
    # Overall confidence mirrors the stub: minimum per-field confidence.
    assert output.confidence == Decimal("0.90")

    prompt = _prompt_text(harness.last_payload())
    assert "extract" in prompt
    assert "EvidencedInvoiceExtraction" in prompt
    assert '"118.00"' in prompt


def test_extract_pdf_paginates_ocr_text_with_page_markers() -> None:
    ocr = _FakeOCRProvider([(1, "PAGE-ONE-CONTENT"), (2, "PAGE-TWO-CONTENT")])
    harness = _Harness(_switching_responder)
    harness.extractor(ocr_provider=ocr).extract(
        document_type=DocumentType.PURCHASE_INVOICE,
        filename="invoice.pdf",
        content=_PDF_BYTES,
    )
    prompt = _prompt_text(harness.last_payload())
    assert "--- page 1 ---" in prompt
    assert "PAGE-ONE-CONTENT" in prompt
    assert "--- page 2 ---" in prompt
    assert "PAGE-TWO-CONTENT" in prompt
    assert ocr.calls == [(_PDF_BYTES, "application/pdf")]


def test_extract_malformed_json_is_output_error_without_retry() -> None:
    harness = _Harness(lambda request: httpx.Response(200, json=_completion("not json {{{")))
    with pytest.raises(ProviderOutputError):
        harness.extractor().extract(
            document_type=DocumentType.PURCHASE_INVOICE,
            filename="invoice.png",
            content=_PNG_BYTES,
        )
    assert harness.attempts == 1


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"supplier_name": {"value": "Acme"}, "unexpected_field": 1}),
        json.dumps({"grand_total": {"value": {"amount": 118.5, "currency": "INR"}}}),
    ],
    ids=["unknown-key", "float-amount"],
)
def test_extract_schema_violating_json_is_output_error(content: str) -> None:
    harness = _Harness(lambda request: httpx.Response(200, json=_completion(content)))
    with pytest.raises(ProviderOutputError):
        harness.extractor().extract(
            document_type=DocumentType.PURCHASE_INVOICE,
            filename="invoice.png",
            content=_PNG_BYTES,
        )
    assert harness.attempts == 1


def test_429_twice_then_success_retries_with_backoff() -> None:
    state = {"calls": 0}

    def responder(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if state["calls"] <= 2:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(200, json=_cassette("classify.json"))

    harness = _Harness(responder)
    result = harness.extractor(backoff_base_seconds=0.01).classify(
        filename="invoice.png",
        mime_type="image/png",
        content=_PNG_BYTES,
    )
    assert result.document_type is DocumentType.PURCHASE_INVOICE
    assert harness.attempts == 3


def test_500_always_raises_unavailable_after_max_retries() -> None:
    harness = _Harness(lambda request: httpx.Response(500, json={"error": "boom"}))
    with pytest.raises(ProviderUnavailable) as excinfo:
        harness.extractor(max_retries=2, backoff_base_seconds=0.01).classify(
            filename="invoice.png",
            mime_type="image/png",
            content=_PNG_BYTES,
        )
    assert excinfo.value.status == 500
    assert harness.attempts == 3


def test_401_raises_provider_error_immediately_with_status() -> None:
    harness = _Harness(lambda request: httpx.Response(401, json={"error": "unauthorized"}))
    with pytest.raises(ProviderError) as excinfo:
        harness.extractor(backoff_base_seconds=0.01).classify(
            filename="invoice.png",
            mime_type="image/png",
            content=_PNG_BYTES,
        )
    assert type(excinfo.value) is ProviderError
    assert excinfo.value.status == 401
    assert harness.attempts == 1


def test_timeout_raises_unavailable_after_retries() -> None:
    def responder(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timed out", request=request)

    harness = _Harness(responder)
    with pytest.raises(ProviderUnavailable) as excinfo:
        harness.extractor(max_retries=2, backoff_base_seconds=0.01).classify(
            filename="invoice.png",
            mime_type="image/png",
            content=_PNG_BYTES,
        )
    assert excinfo.value.status is None
    assert harness.attempts == 3
