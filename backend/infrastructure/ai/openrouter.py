"""OpenRouter ``DocumentExtractor`` (Gate V, T-2.5).

Synchronous, worker-side adapter talking to any OpenAI-compatible
``/chat/completions`` endpoint (OpenRouter by default) with ``httpx``.
Content routing mirrors the stub semantics:

* PDF documents become a text prompt built from OCR page text when an
  :class:`OCRProvider` is configured (classification: the first 8000
  characters; extraction: pages joined with ``--- page N ---`` markers so
  the model can cite page numbers). Without an OCR provider the prompt
  falls back to the first 8000 decoded bytes.
* Image documents are sent as a vision message carrying a base64 data URI.

Failure taxonomy (see ``protocols``): HTTP 429 and 5xx responses, timeouts
and other ``httpx`` transport errors are retried in-process up to
``max_retries`` additional attempts with exponential backoff, then raised
as :class:`ProviderRateLimited` / :class:`ProviderUnavailable` so the
worker's Celery autoretry can take over. Other 4xx responses raise
:class:`ProviderError` immediately. Unparseable or schema-invalid model
output raises :class:`ProviderOutputError` and is never retried.

Document content, prompts and response bodies are never logged; error
messages carry HTTP status codes only.
"""

import base64
import json
import logging
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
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
    OCRProvider,
    ProviderError,
    ProviderOutputError,
    ProviderRateLimited,
    ProviderUnavailable,
)

__all__ = ["OpenRouterExtractor"]

logger = logging.getLogger(__name__)

_PROMPT_VERSION = "openrouter-v1"
_TEXT_CHAR_LIMIT = 8000


@dataclass(frozen=True)
class _ChatOutcome:
    """Message content plus the cost/latency of the successful attempt."""

    content: str
    cost_usd: Decimal | None
    latency_ms: int


def _normalize_mime(mime_type: str) -> str:
    """Bare MIME type, lowercased and without parameters."""
    return mime_type.split(";", 1)[0].strip().lower()


def _decoded_prefix(content: bytes) -> str:
    """First ``_TEXT_CHAR_LIMIT`` bytes decoded leniently (OCR fallback)."""
    return content[:_TEXT_CHAR_LIMIT].decode("utf-8", errors="replace")


def _strip_code_fences(text: str) -> str:
    """Remove a surrounding markdown code fence, if the model added one."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) >= 2 and lines[-1].strip().startswith("```"):
        return "\n".join(lines[1:-1]).strip()
    return "\n".join(lines[1:]).strip()


def _parse_json_object(content: str) -> dict[str, Any]:
    """Parse model content as a JSON object or raise ``ProviderOutputError``."""
    try:
        parsed: Any = json.loads(_strip_code_fences(content))
    except json.JSONDecodeError as exc:
        raise ProviderOutputError("openrouter response content was not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ProviderOutputError("openrouter response content was not a JSON object")
    return parsed


def _response_content(payload: dict[str, Any]) -> str:
    """First choice's message content, or ``ProviderOutputError``."""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProviderOutputError("openrouter response is missing choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise ProviderOutputError("openrouter response choice was not an object")
    message = first.get("message")
    if not isinstance(message, dict):
        raise ProviderOutputError("openrouter response choice is missing a message object")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ProviderOutputError("openrouter response message content was empty")
    return content


def _response_cost(payload: dict[str, Any]) -> Decimal | None:
    """``usage.cost`` as a ``Decimal`` when present and numeric, else None."""
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    raw = usage.get("cost")
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        cost = Decimal(str(raw))
    except InvalidOperation:
        return None
    return cost if cost.is_finite() else None


def _parse_confidence(raw: object) -> Decimal:
    """Model-reported confidence as a ``Decimal`` in [0, 1]."""
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ProviderOutputError("openrouter classify response confidence was missing or invalid")
    try:
        confidence = Decimal(str(raw))
    except InvalidOperation as exc:
        raise ProviderOutputError(
            "openrouter classify response confidence was missing or invalid"
        ) from exc
    if not confidence.is_finite() or confidence < Decimal("0") or confidence > Decimal("1"):
        raise ProviderOutputError("openrouter classify response confidence was out of range")
    return confidence


def _evidenced_confidences(extraction: EvidencedInvoiceExtraction) -> list[Decimal]:
    """Every non-None per-field confidence carried by an extraction."""
    confidences: list[Decimal] = []
    for field_name in EvidencedInvoiceExtraction.model_fields:
        evidence = getattr(extraction, field_name, None)
        confidence = getattr(evidence, "confidence", None)
        if isinstance(confidence, Decimal):
            confidences.append(confidence)
    return confidences


def _text_part(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _image_part(mime_type: str, content: bytes) -> dict[str, Any]:
    encoded = base64.b64encode(content).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}}


class OpenRouterExtractor:
    """``DocumentExtractor`` backed by an OpenAI-compatible chat endpoint."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://openrouter.ai/api/v1",
        ocr_provider: OCRProvider | None = None,
        http_client: httpx.Client | None = None,
        timeout: float = 60.0,
        max_retries: int = 2,
        backoff_base_seconds: float = 1.0,
    ) -> None:
        if not api_key:
            raise ValueError("openrouter api_key must not be empty")
        if not model:
            raise ValueError("openrouter model must not be empty")
        if not base_url:
            raise ValueError("openrouter base_url must not be empty")
        if timeout <= 0:
            raise ValueError(f"timeout must be positive, got {timeout}")
        if max_retries < 0:
            raise ValueError(f"max_retries must be >= 0, got {max_retries}")
        if backoff_base_seconds < 0:
            raise ValueError(f"backoff_base_seconds must be >= 0, got {backoff_base_seconds}")
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._ocr_provider = ocr_provider
        self._http = http_client if http_client is not None else httpx.Client(timeout=timeout)
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds

    def classify(
        self,
        *,
        filename: str,
        mime_type: str,
        content: bytes,
    ) -> ClassificationResult:
        """Classify via chat completion; parses type + confidence as JSON."""
        document_types = ", ".join(document_type.value for document_type in DocumentType)
        prompt = (
            "Please classify the following document.\n"
            f"Choose document_type from: {document_types}.\n"
            "Answer with ONLY a JSON object of the form "
            '{"document_type": "<one of the values above>", "confidence": "0.00-1.00"}.\n'
            "confidence must be a decimal string between 0.00 and 1.00. "
            "No prose or markdown."
        )
        outcome = self._chat_completion(
            content_parts=self._content_parts(
                prompt=prompt,
                content=content,
                mime_type=mime_type,
                paginate_pdf=False,
            )
        )
        parsed = _parse_json_object(outcome.content)
        raw_type = parsed.get("document_type")
        if not isinstance(raw_type, str):
            raise ProviderOutputError("openrouter classify response document_type was missing")
        try:
            document_type = DocumentType(raw_type)
        except ValueError as exc:
            raise ProviderOutputError(
                "openrouter classify response document_type was not recognised"
            ) from exc
        return ClassificationResult(
            document_type=document_type,
            confidence=_parse_confidence(parsed.get("confidence")),
        )

    def extract(
        self,
        *,
        document_type: DocumentType,
        filename: str,
        content: bytes,
    ) -> ExtractionOutput:
        """Extract evidenced invoice fields via chat completion."""
        schema_json = json.dumps(
            EvidencedInvoiceExtraction.model_json_schema(),
            sort_keys=True,
        )
        prompt = (
            f"Please extract the invoice fields from the following "
            f"{document_type.value} document (file: {filename}).\n"
            "Return ONLY a JSON object matching this JSON Schema:\n"
            f"{schema_json}\n"
            "Rules:\n"
            "- Every scalar, money and date field is an evidence object "
            '{"value": ..., "page": ..., "confidence": ..., "source_text": ...}.\n'
            "- Absent fields must carry null values, e.g. "
            '{"value": null, "page": null, "confidence": null, "source_text": null}.\n'
            '- Money values look like {"amount": "118.00", "currency": "INR"} '
            "with amount as a decimal string.\n"
            "- Decimal and confidence values are strings; dates are ISO YYYY-MM-DD strings.\n"
            "- Do not add keys that are not in the schema. No prose or markdown."
        )
        # The extract() protocol carries no mime_type; infer it from the
        # content magic bytes (filename extension as fallback) so PDFs
        # take the OCR path and images take the vision path.
        mime_type = _infer_mime_type(filename=filename, content=content)
        outcome = self._chat_completion(
            content_parts=self._content_parts(
                prompt=prompt,
                content=content,
                mime_type=mime_type,
                paginate_pdf=True,
            )
        )
        parsed = _parse_json_object(outcome.content)
        try:
            extraction = EvidencedInvoiceExtraction.model_validate(parsed)
        except ValidationError as exc:
            raise ProviderOutputError("openrouter extraction failed schema validation") from exc
        evidenced = _evidenced_confidences(extraction)
        confidence = min(evidenced) if evidenced else Decimal("0")
        metadata = ExtractionMetadata(
            provider="openrouter",
            model_name=self._model,
            prompt_version=_PROMPT_VERSION,
            schema_version=SCHEMA_VERSION,
        )
        return ExtractionOutput(
            extraction=extraction,
            metadata=metadata,
            confidence=confidence,
            cost_usd=outcome.cost_usd,
            latency_ms=outcome.latency_ms,
        )

    def _content_parts(
        self,
        *,
        prompt: str,
        content: bytes,
        mime_type: str,
        paginate_pdf: bool,
    ) -> list[dict[str, Any]]:
        """Vision part for images; OCR/decoded text prompt otherwise."""
        normalized = _normalize_mime(mime_type)
        if normalized.startswith("image/"):
            return [_text_part(prompt), _image_part(normalized, content)]
        if normalized == "application/pdf" and self._ocr_provider is not None:
            ocr_result = self._ocr_provider.extract_text(content=content, mime_type=normalized)
            if paginate_pdf:
                text = "\n\n".join(
                    f"--- page {page.page_number} ---\n{page.text}" for page in ocr_result.pages
                )
            else:
                text = "\n".join(page.text for page in ocr_result.pages)[:_TEXT_CHAR_LIMIT]
        else:
            text = _decoded_prefix(content)
        return [_text_part(f"{prompt}\n\nDocument text:\n{text}")]

    def _chat_completion(self, *, content_parts: list[dict[str, Any]]) -> _ChatOutcome:
        """POST /chat/completions with bounded in-process retries.

        Only 429 / 5xx / transport failures retry (``max_retries`` extra
        attempts, ``backoff_base_seconds * 2**attempt`` sleeps); other 4xx
        raise immediately. Latency is the final successful attempt's
        duration in whole milliseconds.
        """
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": "user", "content": content_parts}],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        last_error: ProviderError | None = None
        for attempt in range(self._max_retries + 1):
            started = time.monotonic()
            try:
                response = self._http.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self._timeout,
                )
            except httpx.TimeoutException:
                last_error = ProviderUnavailable("openrouter request timed out")
            except httpx.HTTPError:
                last_error = ProviderUnavailable("openrouter request failed (transport error)")
            else:
                status = response.status_code
                if status == 429:
                    last_error = ProviderRateLimited(
                        "openrouter rate limited (status 429)", status=429
                    )
                elif 500 <= status <= 599:
                    last_error = ProviderUnavailable(
                        f"openrouter server error (status {status})", status=status
                    )
                elif status < 200 or status >= 300:
                    raise ProviderError(
                        f"openrouter request failed (status {status})", status=status
                    )
                else:
                    latency_ms = int((time.monotonic() - started) * 1000)
                    try:
                        body: Any = response.json()
                    except ValueError as exc:
                        raise ProviderOutputError("openrouter response was not valid JSON") from exc
                    if not isinstance(body, dict):
                        raise ProviderOutputError("openrouter response was not a JSON object")
                    return _ChatOutcome(
                        content=_response_content(body),
                        cost_usd=_response_cost(body),
                        latency_ms=latency_ms,
                    )
            if attempt < self._max_retries:
                logger.warning(
                    "openrouter attempt %s failed (status %s); retrying",
                    attempt + 1,
                    last_error.status if last_error is not None else None,
                )
                time.sleep(self._backoff_base_seconds * (2**attempt))
        if last_error is not None:
            raise last_error
        raise ProviderUnavailable("openrouter request failed")


def _infer_mime_type(*, filename: str, content: bytes) -> str:
    """MIME type for ``extract`` (its protocol carries none).

    Magic bytes win (PDF/PNG/JPEG/GIF/WebP signatures); the filename
    extension is the fallback for synthetic/fixture bytes.
    """
    if content.startswith(b"%PDF"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    lowered = filename.lower()
    if lowered.endswith(".png"):
        return "image/png"
    if lowered.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if lowered.endswith(".gif"):
        return "image/gif"
    if lowered.endswith(".webp"):
        return "image/webp"
    if lowered.endswith(".pdf"):
        return "application/pdf"
    return "application/octet-stream"
