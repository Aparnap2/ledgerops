"""Chaos harness (T-6.2, spec §12.3): fault-injection seams shared by the suite.

Patterns copied (minimally) from ``test_openrouter_pipeline.py``: the patched
``backend.infrastructure.ai.factory.extractor_from_settings`` seam returning a
real ``OpenRouterExtractor`` backed by ``httpx.MockTransport``, handler modes
scripting provider failures, and DB state read back through the owner engine.

One deliberate deviation from the pipeline tests: most chaos cases drive one
delivery at a time via ``task.run(...)`` instead of the eager outbox relay.
Eager Celery autoretry would consume a "fail once" injection inside a single
relay call and hide the intermediate (resumable) state the case must assert.
``.run`` executes exactly one delivery of ``classify_and_extract`` (retries=0,
max_retries=3), so a transient failure releases the fenced claim and raises,
leaving the run RUNNING-but-released for the test's explicit redelivery.
Deterministic failures return normally (``{"failed": True, ...}``), exactly as
through the relay.
"""

import json
import time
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
from backend.infrastructure.ai.protocols import (
    DocumentExtractor,
    OCRPage,
    OCRResult,
    ProviderUnavailable,
)
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine

PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\nchaos-suite-body\nendstream\n"

OCR_TEXT = "Acme Supplies Pvt Ltd Buyer Co INV-1001 INR 100.00 9.00 118.00 2026-12-01"

_CLASSIFY_CONTENT = json.dumps({"document_type": "PURCHASE_INVOICE", "confidence": "0.95"})

# Complete evidenced invoice reconciling under the validation ruleset (same
# shape as test_openrouter_pipeline.py).
EVIDENCED_INVOICE: dict[str, Any] = {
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
_EXTRACT_CONTENT = json.dumps(EVIDENCED_INVOICE)


def _user_prompt_text(raw: bytes) -> str:
    """User-message text from a chat-completions request body (lowercased)."""
    try:
        payload: Any = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    texts: list[str] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict) or message.get("role") == "system":
            continue
        content = message.get("content")
        if isinstance(content, list):
            texts.extend(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        elif isinstance(content, str):
            texts.append(content)
    return "".join(texts).lower()


def _chat_completion(content: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-chaos-test",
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
    }


class CannedOpenRouterHandler:
    """``httpx.MockTransport`` handler with scriptable chaos modes.

    Modes: ``ok`` (default), ``extract-500`` (500 on every extract),
    ``malformed-extract`` (200 with non-JSON model content on extract),
    ``malformed-200-body`` (HTTP 200 whose body is not JSON at all).
    """

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.classify_calls = 0
        self.extract_calls = 0
        self.mode = "ok"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        text = request.content.decode("utf-8", errors="replace").lower()
        self.requests.append(text)
        user_text = _user_prompt_text(request.content)
        is_classify = "classify" in user_text
        if is_classify:
            self.classify_calls += 1
        else:
            self.extract_calls += 1

        if self.mode == "malformed-200-body":
            return httpx.Response(200, content=b"{not-json-at-all")
        if self.mode == "extract-500" and not is_classify:
            return httpx.Response(500, json={"error": {"message": "boom", "code": 500}})
        if self.mode == "malformed-extract" and not is_classify:
            return httpx.Response(200, json=_chat_completion("{not json"))
        content = _CLASSIFY_CONTENT if is_classify else _EXTRACT_CONTENT
        return httpx.Response(200, json=_chat_completion(content))


class MutableOCRProvider:
    """OCR stand-in whose failure mode the test flips between deliveries."""

    def __init__(self) -> None:
        self.mode = "ok"
        self.calls = 0

    def extract_text(self, *, content: bytes, mime_type: str) -> OCRResult:
        self.calls += 1
        if self.mode == "fail":
            raise ProviderUnavailable("chaos OCR unavailable")
        if self.mode == "hang-then-fail":
            # Bounded hang: proves the pipeline surfaces a ProviderError
            # instead of wedging, without stalling the suite.
            time.sleep(0.3)
            raise ProviderUnavailable("chaos OCR timed out (bounded hang)")
        return OCRResult(pages=[OCRPage(page_number=1, text=OCR_TEXT)], language="english")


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
async def chaos_env(
    test_database_url: URL,
    seeded_user: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncClient, Settings, CannedOpenRouterHandler, MutableOCRProvider]]:
    """API + worker wired to a MockTransport OpenRouter extractor."""
    pytest.importorskip("backend.infrastructure.ai.openrouter")
    handler = CannedOpenRouterHandler()
    ocr = MutableOCRProvider()

    def _extractor_from_settings(
        settings: Settings, *, http_client: httpx.Client | None = None
    ) -> DocumentExtractor:
        from backend.infrastructure.ai.openrouter import OpenRouterExtractor

        secret = settings.openrouter_api_key
        return OpenRouterExtractor(
            api_key=secret.get_secret_value() if secret is not None else "test-key",
            model=settings.model_name,
            base_url=settings.openrouter_base_url,
            ocr_provider=ocr,
            http_client=http_client or httpx.Client(transport=httpx.MockTransport(handler)),
            backoff_base_seconds=0.01,
            # Celery owns retries, exactly like the real factory.
            max_retries=0,
        )

    async with _client(test_database_url, tmp_path) as (client, settings):
        monkeypatch.setattr("apps.worker.processing_tasks.get_settings", lambda: settings)
        monkeypatch.setattr(
            "apps.worker.document_tasks.resolve_sync_app_url",
            lambda: app_engine_url(test_database_url).render_as_string(hide_password=False),
        )
        monkeypatch.setattr(
            "backend.infrastructure.ai.factory.extractor_from_settings",
            _extractor_from_settings,
        )
        yield client, settings, handler, ocr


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


def relay(test_database_url: URL) -> dict[str, int]:
    from apps.worker import document_tasks  # noqa: F401 - registers routes
    from apps.worker.outbox_tasks import _publish

    return relay_once(
        test_database_url.render_as_string(hide_password=False),
        _publish,
        known_event_types={"document.uploaded"},
    )


async def enter_firm(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    login = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    assert selected.status_code == 200, selected.text


async def upload_pdf(
    api: AsyncClient, seeded_user: dict[str, str], content: bytes = PDF_BYTES
) -> dict[str, Any]:
    response = await api.post(
        "/api/documents",
        files={"file": ("bill.pdf", content, "application/pdf")},
        data={"client_id": seeded_user["client"]},
    )
    assert response.status_code == 201, response.text
    payload: dict[str, Any] = response.json()
    return payload


def owner_scalar(database_url: URL, sql: str, params: dict[str, Any]) -> Any:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            return conn.execute(text(sql), params).scalar_one()
    finally:
        engine.dispose()


def owner_rows(database_url: URL, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
    finally:
        engine.dispose()
    return [dict(row) for row in rows]


def latest_run_id(test_database_url: URL, document_id: str) -> str:
    return str(
        owner_scalar(
            test_database_url,
            "SELECT id FROM processing_runs WHERE document_id = :doc "
            "ORDER BY created_at DESC LIMIT 1",
            {"doc": document_id},
        )
    )


def pipeline_state(
    test_database_url: URL, tenant_id: str, document_id: str
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """(document, latest run, extractions) read through the owner engine."""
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
                        "SELECT status, error_type, claim_generation FROM processing_runs "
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
                        "SELECT processing_status FROM extractions "
                        "WHERE tenant_id = :t AND document_id = :doc ORDER BY created_at"
                    ),
                    {"t": tenant_id, "doc": document_id},
                )
                .mappings()
                .all()
            )
            return dict(document), dict(run), [dict(row) for row in extractions]
    finally:
        engine.dispose()


def count_for_document(test_database_url: URL, table: str, document_id: str) -> int:
    """Row count for one document in a tenant-scoped table (constant table)."""
    return int(
        owner_scalar(
            test_database_url,
            f"SELECT count(*) FROM {table} WHERE document_id = :doc",  # noqa: S608
            {"doc": document_id},
        )
    )


def classify_and_extract_task() -> Any:
    return celery_app.tasks["ledgerops.documents.classify_and_extract"]


def deliver_once(*, document_id: str, run_id: str, tenant_id: str) -> dict[str, Any]:
    """Exactly one synchronous delivery of classify_and_extract (no autoretry)."""
    result: dict[str, Any] = classify_and_extract_task().run(
        document_id=document_id, run_id=run_id, tenant_id=tenant_id
    )
    return result


def expire_run_claim(test_database_url: URL, run_id: str) -> None:
    """Backdate a run's claim lease, simulating a dead owner's expiry."""
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE processing_runs SET claim_expires_at = now() - interval '1 second' "
                    "WHERE id = :r"
                ),
                {"r": run_id},
            )
    finally:
        engine.dispose()
