"""Provider chaos (T-6.2, spec §12.3): OCR timeout/failure and malformed
provider bodies.

Adapter-level cases use a bounded fake tesseract binary / MockTransport so
the failure taxonomy is pinned without depending on host OCR binaries.
The pipeline-level OCR case flips the shared OCR double between deliveries.
"""

import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.engine import URL
from tests.integration.chaos.conftest import (
    OCR_TEXT,
    CannedOpenRouterHandler,
    MutableOCRProvider,
    count_for_document,
    deliver_once,
    enter_firm,
    latest_run_id,
    pipeline_state,
    upload_pdf,
)

from backend.infrastructure.ai.ocr.tesseract import TesseractOCRProvider
from backend.infrastructure.ai.openrouter import OpenRouterExtractor
from backend.infrastructure.ai.protocols import (
    ProviderError,
    ProviderOutputError,
    ProviderUnavailable,
)

pytestmark = pytest.mark.integration


def _write_fake_binary(tmp_path: Path, body: str) -> str:
    script = tmp_path / "fake-tesseract"
    script.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    script.chmod(0o755)
    return str(script)


def test_ocr_timeout_is_bounded_and_surfaces_provider_unavailable(tmp_path: Path) -> None:
    """§12.3 'OCR provider timeout -> retry or explicit failure'.

    A tesseract binary that hangs past the provider's 1s subprocess timeout
    must surface as retryable ProviderUnavailable quickly — never a bare
    subprocess TimeoutExpired, never an unbounded hang.
    """
    hanging = _write_fake_binary(tmp_path, "import time; time.sleep(30)")
    provider = TesseractOCRProvider(binary=hanging, timeout=1)

    started = time.monotonic()
    with pytest.raises(ProviderUnavailable, match="timed out"):
        provider.extract_text(content=b"\x89PNG\r\n\x1a\nfake", mime_type="image/png")
    elapsed = time.monotonic() - started

    assert elapsed < 10  # bounded by the 1s timeout, not the 30s sleep


def test_ocr_binary_failure_surfaces_provider_error_not_partial_text(tmp_path: Path) -> None:
    """Non-zero OCR exit -> ProviderError (failed), no partial page text."""
    failing = _write_fake_binary(
        tmp_path,
        "import sys; sys.stderr.write('chaos ocr exploded'); sys.exit(3)",
    )
    provider = TesseractOCRProvider(binary=failing, timeout=5)

    with pytest.raises(ProviderError, match="exit code 3"):
        provider.extract_text(content=b"\x89PNG\r\n\x1a\nfake", mime_type="image/png")


def test_malformed_200_body_is_provider_output_error() -> None:
    """Adapter level: HTTP 200 with a non-JSON body -> ProviderOutputError.

    Deterministic (never retried in-process): max_retries=0 mirrors the
    factory wiring, so exactly one HTTP request is made.
    """
    requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=b"<html>not json</html>")

    extractor = OpenRouterExtractor(
        api_key="test-key",
        model="test-model",
        ocr_provider=MutableOCRProvider(),
        http_client=httpx.Client(transport=httpx.MockTransport(_handler)),
        max_retries=0,
        backoff_base_seconds=0.01,
    )

    with pytest.raises(ProviderOutputError):
        extractor.classify(filename="bill.pdf", mime_type="application/pdf", content=b"%PDF-chaos")
    assert len(requests) == 1


async def test_ocr_failure_pipeline_is_resumable_and_never_validating(
    chaos_env: tuple[Any, Any, CannedOpenRouterHandler, MutableOCRProvider],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    """§12.3 OCR timeout at pipeline level.

    OCR raises ProviderUnavailable during classify (bounded hang). The
    document must not be stuck in VALIDATING and must not gain a partial
    extraction: it stays CLASSIFYING with the run resumable. Once OCR is
    healthy, redelivery completes with exactly one extraction.
    """
    api, _settings, handler, ocr = chaos_env
    ocr.mode = "hang-then-fail"

    await enter_firm(api, seeded_user)
    uploaded = await upload_pdf(api, seeded_user)
    document_id = uploaded["id"]
    run_id = latest_run_id(test_database_url, document_id)

    started = time.monotonic()
    with pytest.raises(ProviderUnavailable):
        deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])
    assert time.monotonic() - started < 10  # bounded, not wedged

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "CLASSIFYING"  # resumable, NOT stuck VALIDATING
    assert run["status"] == "RUNNING"
    assert extractions == []  # no partial extraction row
    assert count_for_document(test_database_url, "classifications", document_id) == 0
    # OCR died before any provider HTTP call was spent.
    assert handler.classify_calls == 0
    assert handler.extract_calls == 0

    ocr.mode = "ok"
    result = deliver_once(document_id=document_id, run_id=run_id, tenant_id=seeded_user["tenant"])
    assert result.get("failed") is not True

    document, run, extractions = pipeline_state(
        test_database_url, seeded_user["tenant"], document_id
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1
    assert handler.classify_calls == 1
    assert handler.extract_calls == 1
    # Sanity: the healthy OCR double serves the evidenced page text.
    assert "INV-1001" in OCR_TEXT
