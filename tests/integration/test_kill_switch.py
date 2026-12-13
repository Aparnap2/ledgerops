"""Processing kill switch (T-6.3): PROCESSING_PAUSED gates only the
classify/extract hop.

Upload proves intake is unaffected while paused. The relayed pipeline
must ack ``{"paused": True}`` before claiming the run: the run stays
QUEUED, the document stays RECEIVED, and no provider call is recorded.
Lifting the pause and redelivering the same task proceeds normally.
"""

import hashlib
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from tests.support import app_async_url, app_engine_url

from apps.api.main import create_app
from apps.worker.celery_app import app as celery_app
from apps.worker.dlq import configure_dlq
from backend.application.services.outbox_relay import relay_once
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine
from backend.infrastructure.observability import refresh_ops_metrics

pytestmark = pytest.mark.integration

PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\nkill-switch-body\nendstream\n"
PDF_SHA256 = hashlib.sha256(PDF_BYTES).hexdigest()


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
            "extraction_fixture_path": str(tmp_path / "fixtures.json"),
            "processing_paused": True,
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
async def kill_switch_env(
    test_database_url: URL,
    seeded_user: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncClient, Settings, dict[str, bool]]]:
    paused: dict[str, bool] = {"value": True}
    async with _client(test_database_url, tmp_path) as (client, settings):

        def _worker_settings() -> Settings:
            return settings.model_copy(update={"processing_paused": paused["value"]})

        monkeypatch.setattr("apps.worker.processing_tasks.get_settings", _worker_settings)
        monkeypatch.setattr(
            "apps.worker.document_tasks.resolve_sync_app_url",
            lambda: app_engine_url(test_database_url).render_as_string(hide_password=False),
        )
        yield client, settings, paused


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


def _write_confident_fixture(tmp_path: Path) -> None:
    evidenced = {
        "supplier_name": {
            "value": "Acme Supplies Pvt Ltd",
            "page": 1,
            "source_text": "Acme Supplies Pvt Ltd",
            "confidence": "0.95",
        },
        "invoice_number": {
            "value": "INV-1001",
            "page": 1,
            "source_text": "INV-1001",
            "confidence": "0.98",
        },
        "invoice_date": {"value": "2026-12-01", "page": 1, "confidence": "0.90"},
        "grand_total": {
            "value": {"amount": "118.00", "currency": "INR"},
            "page": 1,
            "source_text": "118.00",
            "confidence": "0.90",
        },
    }
    (tmp_path / "fixtures.json").write_text(
        json.dumps(
            {
                PDF_SHA256: {
                    "document_type": "PURCHASE_INVOICE",
                    "confidence": "0.95",
                    "extraction_json": json.dumps(evidenced),
                }
            }
        ),
        encoding="utf-8",
    )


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
    return response.json()


def _state(
    test_database_url: URL, tenant_id: str, document_id: str
) -> tuple[dict[str, Any], dict[str, Any], int, list[dict[str, Any]]]:
    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            document = dict(
                conn.execute(
                    text("SELECT status, document_type FROM documents WHERE id = :id"),
                    {"id": document_id},
                )
                .mappings()
                .one()
            )
            run = dict(
                conn.execute(
                    text(
                        "SELECT id, status, error_type FROM processing_runs "
                        "WHERE document_id = :id ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"id": document_id},
                )
                .mappings()
                .one()
            )
            provider_calls = conn.execute(
                text("SELECT count(*) FROM provider_calls WHERE run_id = :run"),
                {"run": run["id"]},
            ).scalar_one()
            extractions = [
                dict(row)
                for row in conn.execute(
                    text(
                        "SELECT provider, processing_status FROM extractions "
                        "WHERE tenant_id = :t AND document_id = :doc"
                    ),
                    {"t": tenant_id, "doc": document_id},
                )
                .mappings()
                .all()
            ]
            return document, run, int(provider_calls), extractions
    finally:
        engine.dispose()


async def test_upload_intake_unaffected_while_paused(
    kill_switch_env: tuple[AsyncClient, Settings, dict[str, bool]],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _settings, paused = kill_switch_env
    assert paused["value"] is True
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)
    assert uploaded["status"] == "RECEIVED"

    document, run, provider_calls, extractions = _state(
        test_database_url, seeded_user["tenant"], uploaded["id"]
    )
    assert document["status"] == "RECEIVED"
    assert run["status"] == "QUEUED"
    assert provider_calls == 0
    assert extractions == []


async def test_paused_run_stays_queued_then_resumes_on_redelivery(
    kill_switch_env: tuple[AsyncClient, Settings, dict[str, bool]],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings, paused = kill_switch_env
    paused["value"] = True
    _write_confident_fixture(tmp_path)
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    # Intake ran (audit/run chaining), but classify acked paused before
    # claiming: nothing claimed, no provider spend, run still QUEUED.
    document, run, provider_calls, extractions = _state(
        test_database_url, seeded_user["tenant"], uploaded["id"]
    )
    assert document["status"] == "RECEIVED"
    assert run["status"] == "QUEUED"
    assert provider_calls == 0
    assert extractions == []

    task = celery_app.tasks["ledgerops.documents.classify_and_extract"]
    outcome = task.run(
        document_id=uploaded["id"],
        run_id=str(run["id"]),
        tenant_id=seeded_user["tenant"],
    )
    assert outcome == {"paused": True}
    document, run, provider_calls, _extractions = _state(
        test_database_url, seeded_user["tenant"], uploaded["id"]
    )
    assert document["status"] == "RECEIVED"
    assert run["status"] == "QUEUED"
    assert provider_calls == 0

    # Ops gauges refresh from the owner engine to the live counts.
    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            expected_queued = conn.execute(
                text("SELECT count(*) FROM processing_runs WHERE status = 'QUEUED'")
            ).scalar_one()
            expected_running = conn.execute(
                text("SELECT count(*) FROM processing_runs WHERE status = 'RUNNING'")
            ).scalar_one()
            expected_dlq = conn.execute(text("SELECT count(*) FROM dead_letter_tasks")).scalar_one()
        refreshed = refresh_ops_metrics(engine)
    finally:
        engine.dispose()
    assert refreshed["processing_runs_queued"] == float(expected_queued)
    assert refreshed["processing_runs_running"] == float(expected_running)
    assert refreshed["dlq_depth"] == float(expected_dlq)

    # Lift the pause: the same queued run proceeds on redelivery.
    paused["value"] = False
    result = task.run(
        document_id=uploaded["id"],
        run_id=str(run["id"]),
        tenant_id=seeded_user["tenant"],
    )
    assert result.get("paused") is not True

    document, run, provider_calls, extractions = _state(
        test_database_url, seeded_user["tenant"], uploaded["id"]
    )
    assert document["status"] == "VALIDATING"
    assert document["document_type"] == "PURCHASE_INVOICE"
    assert run["status"] == "SUCCEEDED"
    assert provider_calls >= 1
    assert len(extractions) == 1
