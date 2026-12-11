"""OpenRouter pipeline (Gate V): real factory-routed provider, mocked HTTP.

Upload -> outbox relay (eager) -> process_intake -> classify_and_extract,
with the extractor built by a patched
``backend.infrastructure.ai.factory.extractor_from_settings`` (the seam
``apps.worker.processing_tasks`` looks the factory up through) returning a
real ``OpenRouterExtractor`` whose HTTP client is backed by an
``httpx.MockTransport`` serving canned chat-completion responses. No real
network call is ever made.

The canned handler switches on the ``classify`` / ``extract`` markers in the
request prompt text. If a prompt mentions both markers or neither, it falls
back to call order (the pipeline always classifies first, extracts second),
so the mock stays correct even if the adapter's prompt wording changes.

The pipeline test skips cleanly until
``backend.infrastructure.ai.openrouter`` has landed; the factory unit tests
at the bottom of this file run regardless (the stub and error branches
never import the adapter).
"""

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from tests.support import app_async_url, app_engine_url

from apps.api.main import create_app
from apps.worker.celery_app import app as celery_app
from apps.worker.dlq import configure_dlq
from backend.application.services.outbox_relay import relay_once
from backend.infrastructure.ai.factory import extractor_from_settings as factory_extractor
from backend.infrastructure.ai.protocols import DocumentExtractor, OCRPage, OCRResult
from backend.infrastructure.ai.stub import StubExtractor
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine

pytestmark = pytest.mark.integration

PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\nopenrouter-pipeline-body\nendstream\n"

_OCR_TEXT = "Acme Supplies Pvt Ltd INV-1001 2026-12-01 Total 118.00"

_CLASSIFY_CONTENT = json.dumps({"document_type": "PURCHASE_INVOICE", "confidence": "0.95"})

# Complete evidenced invoice, reconciling under the validation ruleset:
# one line at 100.00 taxable (line total_amount is the pre-tax
# quantity x unit_price amount, VAL-006) plus 18% tax (9.00 CGST + 9.00
# SGST) equals the 118.00 grand total. All money and decimal values are
# strings, as the contracts' StrictDecimal requires.
_EVIDENCED_INVOICE: dict[str, Any] = {
    "supplier_name": {
        "value": "Acme Supplies Pvt Ltd",
        "page": 1,
        "source_text": "Acme Supplies Pvt Ltd",
        "confidence": "0.95",
    },
    "buyer_name": {
        "value": "Buyer Co",
        "page": 1,
        "source_text": "Buyer Co",
        "confidence": "0.90",
    },
    "invoice_number": {
        "value": "INV-1001",
        "page": 1,
        "source_text": "INV-1001",
        "confidence": "0.98",
    },
    "invoice_date": {"value": "2026-12-01", "page": 1, "confidence": "0.90"},
    "due_date": {"value": "2026-12-15", "page": 1, "confidence": "0.90"},
    "currency": {"value": "INR", "page": 1, "source_text": "INR", "confidence": "0.95"},
    "taxable_value": {
        "value": {"amount": "100.00", "currency": "INR"},
        "page": 1,
        "source_text": "100.00",
        "confidence": "0.90",
    },
    "cgst": {
        "value": {"amount": "9.00", "currency": "INR"},
        "page": 1,
        "source_text": "9.00",
        "confidence": "0.90",
    },
    "sgst": {
        "value": {"amount": "9.00", "currency": "INR"},
        "page": 1,
        "source_text": "9.00",
        "confidence": "0.90",
    },
    "grand_total": {
        "value": {"amount": "118.00", "currency": "INR"},
        "page": 1,
        "source_text": "118.00",
        "confidence": "0.90",
    },
    "lines": [
        {
            "description": "Office supplies",
            "hsn_sac": "9983",
            "quantity": "1",
            "unit_price": {"amount": "100.00", "currency": "INR"},
            "taxable_value": {"amount": "100.00", "currency": "INR"},
            "tax_rate": "18",
            "tax_amount": {"amount": "18.00", "currency": "INR"},
            "total_amount": {"amount": "100.00", "currency": "INR"},
        }
    ],
}
_EXTRACT_CONTENT = json.dumps(_EVIDENCED_INVOICE)


class _FakeOCRProvider:
    """Deterministic OCR stand-in: canned invoice text, no subprocess."""

    def extract_text(self, *, content: bytes, mime_type: str) -> OCRResult:
        return OCRResult(pages=[OCRPage(page_number=1, text=_OCR_TEXT)], language="english")


class _CannedOpenRouterHandler:
    """``httpx.MockTransport`` handler serving canned chat completions."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self._call_count = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        text = request.content.decode("utf-8", errors="replace").lower()
        self.requests.append(text)
        self._call_count += 1
        has_classify = "classify" in text
        has_extract = "extract" in text
        if has_extract and not has_classify:
            content = _EXTRACT_CONTENT
        elif has_classify and not has_extract:
            content = _CLASSIFY_CONTENT
        elif self._call_count == 1:
            # Ambiguous prompt (both markers or neither): the pipeline
            # always classifies before it extracts.
            content = _CLASSIFY_CONTENT
        else:
            content = _EXTRACT_CONTENT
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-openrouter-pipeline-test",
                "object": "chat.completion",
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 20,
                    "total_tokens": 30,
                    "cost": 0.0025,
                },
            },
        )


@asynccontextmanager
async def _client(
    test_database_url: URL, tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, Settings]]:
    settings = get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False),
            "database_url_sync": test_database_url.render_as_string(hide_password=False),
            "local_storage_root": str(tmp_path / "storage"),
            "max_document_bytes": 4096,
            "ai_provider": "openrouter",
            "openrouter_api_key": SecretStr("test-key"),
            "model_name": "test-model",
            "extraction_fixture_path": None,
        }
    )
    configure_engine(settings.database_url)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://api.local",
        ) as client:
            yield client, settings
    finally:
        await dispose_engine()


@pytest.fixture()
async def openrouter_env(
    test_database_url: URL,
    seeded_user: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncClient, Settings, _CannedOpenRouterHandler]]:
    # Skip cleanly (at fixture setup, not inside the eager Celery task)
    # while the adapter module has not landed yet.
    pytest.importorskip("backend.infrastructure.ai.openrouter")
    handler = _CannedOpenRouterHandler()

    def _extractor_from_settings(
        settings: Settings, *, http_client: httpx.Client | None = None
    ) -> DocumentExtractor:
        from backend.infrastructure.ai.openrouter import OpenRouterExtractor

        secret = settings.openrouter_api_key
        return OpenRouterExtractor(
            api_key=secret.get_secret_value() if secret is not None else "test-key",
            model=settings.model_name,
            base_url=settings.openrouter_base_url,
            ocr_provider=_FakeOCRProvider(),
            http_client=http_client or httpx.Client(transport=httpx.MockTransport(handler)),
            backoff_base_seconds=0.01,
        )

    async with _client(test_database_url, tmp_path) as (client, settings):
        monkeypatch.setattr("apps.worker.processing_tasks.get_settings", lambda: settings)
        monkeypatch.setattr(
            "apps.worker.document_tasks.resolve_sync_app_url",
            lambda: app_engine_url(test_database_url).render_as_string(hide_password=False),
        )
        # processing_tasks calls ``factory.extractor_from_settings(settings)``
        # (attribute lookup on the factory module at call time), so patching
        # the factory module attribute is the seam it picks up.
        monkeypatch.setattr(
            "backend.infrastructure.ai.factory.extractor_from_settings",
            _extractor_from_settings,
        )
        yield client, settings, handler


@pytest.fixture()
def eager() -> Iterator[None]:
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    yield
    celery_app.conf.task_always_eager = previous


@pytest.fixture(autouse=True)
def _dlq_database(test_database_url: URL) -> Iterator[None]:
    configure_dlq(app_engine_url(test_database_url).render_as_string(hide_password=False))
    yield
    configure_dlq(None)


def _relay(test_database_url: URL) -> dict[str, int]:
    from apps.worker import document_tasks  # noqa: F401 - registers routes
    from apps.worker.outbox_tasks import _publish

    return relay_once(
        test_database_url.render_as_string(hide_password=False),
        _publish,
        known_event_types={"document.uploaded"},
    )


async def _enter_firm(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    login = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    assert selected.status_code == 200, selected.text


async def _upload(api: AsyncClient, seeded_user: dict[str, str]) -> dict[str, Any]:
    response = await api.post(
        "/api/documents",
        files={"file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        data={"client_id": seeded_user["client"]},
    )
    assert response.status_code == 201, response.text
    payload: dict[str, Any] = response.json()
    return payload


def _pipeline_state(
    test_database_url: URL, tenant_id: str, document_id: str
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            document = (
                conn.execute(
                    text("SELECT status, document_type FROM documents WHERE id = :id"),
                    {"id": document_id},
                )
                .mappings()
                .one()
            )
            run = (
                conn.execute(
                    text(
                        "SELECT status, error_type FROM processing_runs "
                        "WHERE document_id = :id ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"id": document_id},
                )
                .mappings()
                .one()
            )
            extractions = (
                conn.execute(
                    text(
                        "SELECT provider, model_name, prompt_version, schema_version, "
                        "extracted_data, confidence_data, processing_status FROM extractions "
                        "WHERE tenant_id = :t AND document_id = :doc"
                    ),
                    {"t": tenant_id, "doc": document_id},
                )
                .mappings()
                .all()
            )
            return (
                dict(document),
                dict(run),
                [dict(row) for row in extractions],
            )
    finally:
        engine.dispose()


async def test_openrouter_pipeline_extracts_and_validates(
    openrouter_env: tuple[AsyncClient, Settings, _CannedOpenRouterHandler],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings, handler = openrouter_env
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)
    assert uploaded["status"] == "RECEIVED"

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    # The adapter made both provider calls against the mock transport:
    # classify first, extract second.
    assert len(handler.requests) >= 2

    document, run, extractions = _pipeline_state(
        test_database_url, seeded_user["tenant"], uploaded["id"]
    )
    assert document["status"] == "VALIDATING"
    assert document["document_type"] == "PURCHASE_INVOICE"
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1
    extraction = extractions[0]
    assert extraction["provider"] == "openrouter"
    assert extraction["model_name"] == "test-model"
    assert extraction["schema_version"] == "extraction/v1"
    assert extraction["processing_status"] == "SUCCEEDED"
    assert extraction["extracted_data"]["grand_total"]["value"]["amount"] == "118.00"
    assert extraction["extracted_data"]["grand_total"]["value"]["currency"] == "INR"
    assert extraction["extracted_data"]["lines"][0]["total_amount"]["amount"] == "100.00"


def _settings(**overrides: Any) -> Settings:
    return get_settings().model_copy(update=overrides)


@pytest.mark.parametrize("provider", ["stub", "", " STUB ", "Stub"])
def test_factory_stub_providers_return_stub_extractor(provider: str) -> None:
    settings = _settings(ai_provider=provider, extraction_fixture_path=None)
    extractor = factory_extractor(settings)
    assert isinstance(extractor, StubExtractor)


@pytest.mark.parametrize("api_key", [None, SecretStr("")])
def test_factory_openrouter_without_key_raises(api_key: SecretStr | None) -> None:
    settings = _settings(ai_provider="openrouter", openrouter_api_key=api_key)
    with pytest.raises(
        RuntimeError, match="OPENROUTER_API_KEY is required when AI_PROVIDER=openrouter"
    ):
        factory_extractor(settings)


def test_factory_unknown_provider_raises() -> None:
    settings = _settings(ai_provider="bogus")
    with pytest.raises(RuntimeError, match=r"unknown AI_PROVIDER: 'bogus'"):
        factory_extractor(settings)


def test_factory_openrouter_returns_openrouter_extractor() -> None:
    pytest.importorskip("backend.infrastructure.ai.openrouter")
    from backend.infrastructure.ai.openrouter import OpenRouterExtractor

    settings = _settings(
        ai_provider="openrouter",
        openrouter_api_key=SecretStr("test-key"),
        model_name="test-model",
    )
    extractor = factory_extractor(settings)
    assert isinstance(extractor, OpenRouterExtractor)
