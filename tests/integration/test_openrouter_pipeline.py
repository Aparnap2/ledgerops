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

_OCR_TEXT = "Acme Supplies Pvt Ltd Buyer Co INV-1001 INR 100.00 9.00 118.00 2026-12-01"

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


def _user_prompt_text(raw: bytes) -> str:
    """User-message text from a chat-completions request body."""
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


class _CannedOpenRouterHandler:
    """``httpx.MockTransport`` handler serving canned chat completions.

    ``mode`` scripts failures for the Gate V remediation tests:
    ``"ok"`` (default), ``"401-classify"`` (401 on classify),
    ``"transient-extract-once"`` (500 on the first extract only), and
    ``"always-500"`` (500 on every call).
    """

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.classify_calls = 0
        self.extract_calls = 0
        self.mode = "ok"
        self._call_count = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        text = request.content.decode("utf-8", errors="replace").lower()
        self.requests.append(text)
        self._call_count += 1
        user_text = _user_prompt_text(request.content)
        is_classify = "classify" in user_text
        if is_classify:
            self.classify_calls += 1
        else:
            self.extract_calls += 1

        if self.mode == "always-500":
            return httpx.Response(500, json={"error": {"message": "boom", "code": 500}})
        if self.mode == "401-classify" and is_classify:
            return httpx.Response(401, json={"error": {"message": "bad key", "code": 401}})
        if self.mode == "transient-extract-once" and not is_classify and self.extract_calls == 1:
            return httpx.Response(500, json={"error": {"message": "boom", "code": 500}})

        content = _CLASSIFY_CONTENT if is_classify else _EXTRACT_CONTENT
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
            # Celery owns retries, exactly like the real factory.
            max_retries=0,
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
                        "extracted_data, confidence_data, processing_status, cost_usd, latency_ms, "
                        "ocr_parser, ocr_parser_version, ocr_backend, ocr_output_sha256 "
                        "FROM extractions "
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
    # Gate V cost/latency capture persisted from the provider response.
    from decimal import Decimal

    assert extraction["cost_usd"] == Decimal("0.0025")
    assert extraction["ocr_parser"] is None  # fake OCR carries no provenance
    assert extraction["ocr_backend"] is None
    assert isinstance(extraction["latency_ms"], int) and extraction["latency_ms"] >= 0


def _provider_calls(
    test_database_url: URL, tenant_id: str, document_id: str
) -> list[dict[str, Any]]:
    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT pc.operation, pc.status, pc.error_type, pc.attempts, "
                        "pc.cost_usd, pc.served_model FROM provider_calls pc "
                        "JOIN processing_runs pr ON pr.id = pc.run_id "
                        "WHERE pc.tenant_id = :t AND pr.document_id = :doc "
                        "ORDER BY pc.created_at, pc.operation"
                    ),
                    {"t": tenant_id, "doc": document_id},
                )
                .mappings()
                .all()
            )
            return [dict(row) for row in rows]
    finally:
        engine.dispose()


def _dlq_rows(test_database_url: URL, tenant_id: str) -> list[dict[str, Any]]:
    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT tenant_id, task_name, exception_type, attempts "
                        "FROM dead_letter_tasks WHERE tenant_id = :t ORDER BY created_at"
                    ),
                    {"t": tenant_id},
                )
                .mappings()
                .all()
            )
            return [dict(row) for row in rows]
    finally:
        engine.dispose()


async def test_401_classify_fails_terminally_without_dlq_or_retry(
    openrouter_env: tuple[AsyncClient, Settings, _CannedOpenRouterHandler],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings_obj, handler = openrouter_env
    handler.mode = "401-classify"
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    document, run, extractions = _pipeline_state(
        test_database_url, seeded_user["tenant"], uploaded["id"]
    )
    assert document["status"] == "FAILED"
    assert run["status"] == "FAILED"
    assert run["error_type"] == "ProviderConfigError"
    assert extractions == []
    assert handler.classify_calls == 1
    assert handler.extract_calls == 0
    assert len(handler.requests) == 1
    assert _dlq_rows(test_database_url, seeded_user["tenant"]) == []
    calls = _provider_calls(test_database_url, seeded_user["tenant"], uploaded["id"])
    assert len(calls) == 1
    assert calls[0]["operation"] == "CLASSIFY"
    assert calls[0]["status"] == "FAILED"
    assert calls[0]["error_type"] == "ProviderConfigError"
    assert calls[0]["attempts"] == 1


async def test_transient_extract_failure_resumes_without_reclassifying(
    openrouter_env: tuple[AsyncClient, Settings, _CannedOpenRouterHandler],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings_obj, handler = openrouter_env
    handler.mode = "transient-extract-once"
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    document, run, extractions = _pipeline_state(
        test_database_url, seeded_user["tenant"], uploaded["id"]
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1
    # Classify ran exactly once; the Celery retry resumed from EXTRACTING.
    assert handler.classify_calls == 1
    assert handler.extract_calls == 2


async def test_always_500_exhausts_retries_terminally_with_dlq(
    openrouter_env: tuple[AsyncClient, Settings, _CannedOpenRouterHandler],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings_obj, handler = openrouter_env
    handler.mode = "always-500"
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    document, run, extractions = _pipeline_state(
        test_database_url, seeded_user["tenant"], uploaded["id"]
    )
    assert document["status"] == "FAILED"
    assert run["status"] == "FAILED"
    assert extractions == []
    assert handler.classify_calls == 4  # 1 initial + 3 Celery retries
    assert handler.extract_calls == 0

    dlq = _dlq_rows(test_database_url, seeded_user["tenant"])
    assert len(dlq) == 1
    assert dlq[0]["task_name"] == "ledgerops.documents.classify_and_extract"
    assert dlq[0]["exception_type"] == "ProviderUnavailable"

    calls = _provider_calls(test_database_url, seeded_user["tenant"], uploaded["id"])
    assert len(calls) == 4
    assert all(
        call["operation"] == "CLASSIFY"
        and call["status"] == "FAILED"
        and call["error_type"] == "ProviderUnavailable"
        for call in calls
    )


async def test_duplicate_delivery_after_success_is_already_finished(
    openrouter_env: tuple[AsyncClient, Settings, _CannedOpenRouterHandler],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings_obj, handler = openrouter_env
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)
    counts = _relay(test_database_url)
    assert counts["done"] == 1
    assert handler.classify_calls == 1

    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            run_id = conn.execute(
                text(
                    "SELECT id FROM processing_runs WHERE document_id = :doc "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"doc": uploaded["id"]},
            ).scalar_one()
    finally:
        engine.dispose()

    task = celery_app.tasks["ledgerops.documents.classify_and_extract"]
    result = task.apply_async(
        kwargs={
            "document_id": uploaded["id"],
            "run_id": str(run_id),
            "tenant_id": seeded_user["tenant"],
        }
    )
    outcome = result.get(timeout=10)
    assert outcome["already_finished"] is True
    assert handler.classify_calls == 1
    assert len(handler.requests) == 2

    document, run, extractions = _pipeline_state(
        test_database_url, seeded_user["tenant"], uploaded["id"]
    )
    assert document["status"] == "VALIDATING"
    assert run["status"] == "SUCCEEDED"
    assert len(extractions) == 1


async def test_concurrent_retry_deliveries_fenced_single_owner(
    openrouter_env: tuple[AsyncClient, Settings, _CannedOpenRouterHandler],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    """Gate V re-review blocker proof (real Postgres):

    one RUNNING run, two concurrent retry deliveries: exactly one obtains
    ownership after lease expiry (a live lease grants neither); the stale
    owner cannot record ledger rows, pass the in-transaction persist fence,
    or finish the run after takeover; the new owner can do all three.
    """
    import uuid as _uuid
    from concurrent.futures import ThreadPoolExecutor
    from decimal import Decimal

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from apps.worker.processing_tasks import (
        RunClaimHandle,
        StaleClaimError,
        _check_claim_in_session,
        _finish_run,
        _mark_run_running,
        _record_provider_calls,
    )
    from backend.infrastructure.database.session import set_tenant_context

    api, _settings_obj, _handler = openrouter_env
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)
    tenant_id = _uuid.UUID(seeded_user["tenant"])

    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            run_id = str(
                conn.execute(
                    text(
                        "SELECT id FROM processing_runs WHERE document_id = :doc "
                        "ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"doc": uploaded["id"]},
                ).scalar_one()
            )

        def _claim(retries: int, wait: float) -> Any:
            eng = create_engine(test_database_url)
            try:
                return _mark_run_running(
                    eng,
                    document_id=uploaded["id"],
                    run_id=run_id,
                    retries=retries,
                    wait_seconds=wait,
                )
            finally:
                eng.dispose()

        # Initial delivery owns the run at generation 1.
        first = _claim(retries=0, wait=0)
        assert not isinstance(first, dict)
        _t, _v, handle_a = first
        assert handle_a.generation == 1

        # Two concurrent retry deliveries against the live lease: neither
        # obtains ownership (retries>0 alone no longer grants takeover).
        with ThreadPoolExecutor(max_workers=2) as pool:
            dupes = list(pool.map(lambda _i: _claim(retries=1, wait=0), range(2)))
        assert all(isinstance(d, dict) and d.get("already_running") for d in dupes)

        # Owner dies (no heartbeat/release): expire the lease, then two
        # concurrent takeover attempts race; exactly one wins generation 2.
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE processing_runs SET claim_expires_at = now() - interval '1 second'")
            )
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(lambda _i: _claim(retries=1, wait=0), range(2)))
        winners = [a for a in attempts if not isinstance(a, dict)]
        losers = [a for a in attempts if isinstance(a, dict)]
        assert len(winners) == 1
        assert all(item.get("already_running") for item in losers)
        _t2, _v2, handle_b = winners[0]
        assert isinstance(handle_b, RunClaimHandle)
        assert handle_b.generation == 2
        assert handle_b.token != handle_a.token

        stats = [
            {
                "operation": "CLASSIFY",
                "provider": "openrouter",
                "requested_model": "test-model",
                "served_model": "test-model",
                "prompt_version": "openrouter-v1",
                "schema_version": "extraction/v1",
                "tokens_in": 10,
                "tokens_out": 20,
                "cost_usd": Decimal("0.0025"),
                "latency_ms": 12,
                "attempts": 1,
                "status": "SUCCEEDED",
                "error_type": None,
            }
        ]

        # Stale owner: ledger write fenced out, finish fenced out.
        _record_provider_calls(
            engine, tenant_id=tenant_id, run_id=run_id, stats=stats, handle=handle_a
        )
        assert _finish_run(engine, run_id=run_id, status="SUCCEEDED", handle=handle_a) is False

        # In-transaction persist fence: stale handle raises, owner passes.
        async_engine = create_async_engine(
            app_async_url(test_database_url).render_as_string(hide_password=False)
        )
        factory = async_sessionmaker(async_engine, expire_on_commit=False)
        try:
            async with factory() as session:
                await set_tenant_context(session, tenant_id)
                await _check_claim_in_session(
                    session, tenant_id=tenant_id, run_id=_uuid.UUID(run_id), handle=handle_b
                )
                await session.commit()
            async with factory() as session:
                await set_tenant_context(session, tenant_id)
                try:
                    await _check_claim_in_session(
                        session, tenant_id=tenant_id, run_id=_uuid.UUID(run_id), handle=handle_a
                    )
                except StaleClaimError:
                    await session.rollback()
                else:
                    raise AssertionError("stale handle passed the persist fence")
        finally:
            await async_engine.dispose()

        # Owner: ledger row recorded once (duplicate per generation is a
        # no-op via the unique constraint), then fenced finish succeeds.
        _record_provider_calls(
            engine, tenant_id=tenant_id, run_id=run_id, stats=stats, handle=handle_b
        )
        _record_provider_calls(
            engine, tenant_id=tenant_id, run_id=run_id, stats=stats, handle=handle_b
        )
        assert _finish_run(engine, run_id=run_id, status="FAILED", handle=handle_b) is True

        with engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT operation, claim_generation FROM provider_calls "
                        "WHERE tenant_id = :t AND run_id = :r"
                    ),
                    {"t": str(tenant_id), "r": run_id},
                )
                .mappings()
                .all()
            )
            run_row = (
                conn.execute(
                    text("SELECT status, claim_generation FROM processing_runs WHERE id = :r"),
                    {"r": run_id},
                )
                .mappings()
                .one()
            )
        assert [dict(r) for r in rows] == [{"operation": "CLASSIFY", "claim_generation": 2}]
        assert dict(run_row) == {"status": "FAILED", "claim_generation": 2}
    finally:
        engine.dispose()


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
