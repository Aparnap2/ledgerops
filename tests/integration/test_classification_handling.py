"""Classification result handling (T-2.7): classifications rows + outcomes.

Upload → outbox relay (eager) → process_intake → classify_and_extract,
driven by content-keyed stub fixtures. Asserts the persisted
``classifications`` row, the document outcome, and the audit event for the
CLASSIFIED / REVIEW_REQUIRED / UNSUPPORTED branches.
"""

import hashlib
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from decimal import Decimal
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

pytestmark = pytest.mark.integration

PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\nclassification-handling-body\nendstream\n"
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
async def classification_env(
    test_database_url: URL,
    seeded_user: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncClient, Settings]]:
    async with _client(test_database_url, tmp_path) as (client, settings):
        monkeypatch.setattr("apps.worker.processing_tasks.get_settings", lambda: settings)
        monkeypatch.setattr(
            "apps.worker.document_tasks.resolve_sync_app_url",
            lambda: app_engine_url(test_database_url).render_as_string(hide_password=False),
        )
        yield client, settings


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


def _write_fixtures(tmp_path: Path, fixtures: dict[str, Any]) -> None:
    (tmp_path / "fixtures.json").write_text(json.dumps(fixtures), encoding="utf-8")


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


def _pipeline_state(test_database_url: URL, tenant_id: str, document_id: str) -> dict[str, Any]:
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
                    text("SELECT id FROM extractions WHERE tenant_id = :t AND document_id = :doc"),
                    {"t": tenant_id, "doc": document_id},
                )
                .mappings()
                .all()
            )
            classifications = (
                conn.execute(
                    text(
                        "SELECT document_type, confidence, outcome FROM classifications "
                        "WHERE tenant_id = :t AND document_id = :doc ORDER BY created_at"
                    ),
                    {"t": tenant_id, "doc": document_id},
                )
                .mappings()
                .all()
            )
            audits = (
                conn.execute(
                    text(
                        "SELECT action, actor_type, actor_id, after_data FROM audit_events "
                        "WHERE tenant_id = :t AND resource_type = 'document' "
                        "AND resource_id = :doc ORDER BY created_at"
                    ),
                    {"t": tenant_id, "doc": document_id},
                )
                .mappings()
                .all()
            )
            return {
                "document": dict(document),
                "run": dict(run),
                "extractions": [dict(row) for row in extractions],
                "classifications": [dict(row) for row in classifications],
                "audits": [dict(row) for row in audits],
            }
    finally:
        engine.dispose()


def _audit_for_action(state: dict[str, Any], action: str) -> dict[str, Any] | None:
    for row in state["audits"]:
        if row["action"] == action:
            return row
    return None


async def test_confident_classification_row_and_validating_document(
    classification_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = classification_env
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
    _write_fixtures(
        tmp_path,
        {
            PDF_SHA256: {
                "document_type": "PURCHASE_INVOICE",
                "confidence": "0.95",
                "extraction_json": json.dumps(evidenced),
            }
        },
    )
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    state = _pipeline_state(test_database_url, seeded_user["tenant"], uploaded["id"])
    assert state["document"]["status"] == "VALIDATING"
    assert state["document"]["document_type"] == "PURCHASE_INVOICE"
    assert state["run"]["status"] == "SUCCEEDED"
    assert len(state["extractions"]) == 1
    assert len(state["classifications"]) == 1
    classification = state["classifications"][0]
    assert classification["document_type"] == "PURCHASE_INVOICE"
    assert classification["confidence"] == Decimal("0.95")
    assert classification["outcome"] == "CLASSIFIED"
    assert _audit_for_action(state, "document.classification_review_required") is None
    assert _audit_for_action(state, "document.unsupported") is None


async def test_low_confidence_classification_parks_for_review_without_type(
    classification_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = classification_env
    _write_fixtures(
        tmp_path,
        {
            PDF_SHA256: {
                "document_type": "PURCHASE_INVOICE",
                "confidence": "0.5",
                "extraction_json": "{}",
            }
        },
    )
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    state = _pipeline_state(test_database_url, seeded_user["tenant"], uploaded["id"])
    assert state["document"]["status"] == "REVIEW_REQUIRED"
    assert state["document"]["document_type"] is None
    assert state["run"]["status"] == "SUCCEEDED"
    assert state["extractions"] == []
    assert len(state["classifications"]) == 1
    classification = state["classifications"][0]
    assert classification["document_type"] == "PURCHASE_INVOICE"
    assert classification["confidence"] == Decimal("0.5")
    assert classification["outcome"] == "REVIEW_REQUIRED"

    audit_row = _audit_for_action(state, "document.classification_review_required")
    assert audit_row is not None
    assert audit_row["actor_type"] == "SYSTEM"
    assert audit_row["actor_id"] is None
    assert audit_row["after_data"] == {
        "document_type": "PURCHASE_INVOICE",
        "confidence": "0.5",
        "outcome": "REVIEW_REQUIRED",
    }
    assert _audit_for_action(state, "document.unsupported") is None


async def test_unknown_classification_is_unsupported_with_audit(
    classification_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = classification_env
    _write_fixtures(tmp_path, {})
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    state = _pipeline_state(test_database_url, seeded_user["tenant"], uploaded["id"])
    assert state["document"]["status"] == "REVIEW_REQUIRED"
    assert state["document"]["document_type"] is None
    assert state["run"]["status"] == "SUCCEEDED"
    assert state["extractions"] == []
    assert len(state["classifications"]) == 1
    classification = state["classifications"][0]
    assert classification["document_type"] is None
    assert classification["confidence"] == Decimal("0")
    assert classification["outcome"] == "UNSUPPORTED"

    audit_row = _audit_for_action(state, "document.unsupported")
    assert audit_row is not None
    assert audit_row["actor_type"] == "SYSTEM"
    assert audit_row["actor_id"] is None
    assert audit_row["after_data"] == {
        "document_type": None,
        "confidence": "0",
        "outcome": "UNSUPPORTED",
    }
    assert _audit_for_action(state, "document.classification_review_required") is None
