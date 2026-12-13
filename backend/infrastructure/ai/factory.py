"""Provider factory (Gate V): build the configured ``DocumentExtractor``.

``extractor_from_settings`` is the single construction seam used by the
processing worker, so provider selection lives in exactly one place:

* ``AI_PROVIDER`` unset/empty or ``"stub"`` (default) — the deterministic
  fixture-backed stub, preserving pre-Gate-V behaviour (fixtures are loaded
  from ``settings.extraction_fixture_path``).
* ``"openrouter"`` — :class:`OpenRouterExtractor` wired with the settingsful
  API key/model/base URL and the OCR provider selected by
  ``OCR_PROVIDER`` (default :class:`TesseractOCRProvider`; the opt-in
  LiteParse spike when ``ocr_provider="liteparse"``). The adapter module
  is imported lazily, inside this branch only, so stub-only deployments
  (and tests that patch this factory) never depend on the real provider
  module being importable.
* anything else — :class:`RuntimeError`, fail fast at construction rather
  than silently falling back to a provider nobody asked for.

Matching on the provider name is case-insensitive and ignores surrounding
whitespace. An ``openrouter`` provider without an API key is likewise a
:class:`RuntimeError` raised *before* the lazy adapter import, so the
misconfiguration is reported identically whether or not the adapter module
has landed yet.
"""

import shutil

import httpx

from backend.infrastructure.ai import stub
from backend.infrastructure.ai.ocr.liteparse_adapter import LiteParseOCRAdapter
from backend.infrastructure.ai.ocr.tesseract import TesseractOCRProvider
from backend.infrastructure.ai.protocols import (
    DocumentExtractor,
    OCRProvider,
    ProviderConfigError,
)
from backend.infrastructure.config import Settings

__all__ = ["extractor_from_settings"]


def _tesseract_ocr_provider() -> TesseractOCRProvider:
    """Build the default OCR provider, failing fast on missing binaries."""
    if shutil.which("tesseract") is None or shutil.which("pdftoppm") is None:
        raise ProviderConfigError("tesseract and pdftoppm binaries are required for OpenRouter OCR")
    return TesseractOCRProvider()


def _ocr_provider_from_settings(settings: Settings) -> OCRProvider:
    """Build the OCR provider selected by ``settings.ocr_provider``.

    Matching is case-insensitive and ignores surrounding whitespace (the
    settings type is a ``Literal``, but stay defensive against values
    smuggled past validation). ``"tesseract"`` (the default) preserves the
    existing provider and its missing-binary errors; ``"liteparse"``
    builds the opt-in LiteParse adapter — construction imports nothing, so
    a missing optional package only fails at first parse.
    """
    provider = str(settings.ocr_provider).strip().lower()
    if provider == "liteparse":
        return LiteParseOCRAdapter(backend=settings.liteparse_backend)
    if provider == "tesseract":
        return _tesseract_ocr_provider()
    raise ProviderConfigError(f"unknown OCR_PROVIDER: {provider!r}")


def extractor_from_settings(
    settings: Settings, *, http_client: httpx.Client | None = None
) -> DocumentExtractor:
    """Return the extractor selected by ``settings.ai_provider``.

    Args:
        settings: Application settings carrying the provider selection, the
            OpenRouter credentials/model/base URL, and (for the stub) the
            fixtures path.
        http_client: Optional pre-configured HTTP client handed to the
            OpenRouter adapter (the MockTransport seam for tests). Ignored
            by the stub, which performs no HTTP. ``None`` lets the adapter
            build its own client.

    Returns:
        A ``DocumentExtractor`` for the selected provider.

    Raises:
        RuntimeError: If ``ai_provider`` is ``"openrouter"`` but
            ``openrouter_api_key`` is unset/empty, or if ``ai_provider``
            names no known provider.
    """
    provider = settings.ai_provider.strip().lower()
    if provider in ("", "stub"):
        return stub.extractor_from_settings(settings)
    if provider == "openrouter":
        api_key_secret = settings.openrouter_api_key
        api_key = api_key_secret.get_secret_value() if api_key_secret is not None else ""
        if not api_key:
            raise RuntimeError("OPENROUTER_API_KEY is required when AI_PROVIDER=openrouter")
        # Lazy import: the adapter may land independently of this factory,
        # and stub deployments must not require it to exist.
        from backend.infrastructure.ai.openrouter import OpenRouterExtractor

        return OpenRouterExtractor(
            api_key=api_key,
            model=settings.model_name,
            base_url=settings.openrouter_base_url,
            ocr_provider=_ocr_provider_from_settings(settings),
            http_client=http_client,
            # Celery owns retries; the adapter makes exactly one attempt.
            max_retries=0,
            timeout=float(settings.ai_timeout_seconds),
        )
    raise RuntimeError(f"unknown AI_PROVIDER: {provider!r}")
