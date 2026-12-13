"""Review-bundle API (T-4.1): document + extraction + validation + context.

Upload → outbox relay (eager; classification, extraction and validation
run in the worker flow) → GET /api/documents/{id}/review-bundle, driven
by content-keyed stub fixtures pointed at by
``settings.extraction_fixture_path``.
"""

import hashlib
import json
import uuid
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

pytestmark = pytest.mark.integration

COMPLETE_PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\nreview-bundle-complete\nendstream\n"
INCOMPLETE_PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\nreview-bundle-incomplete\nendstream\n"

_EVIDENCED_BASE: dict[str, Any] = {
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
}
COMPLETE_EVIDENCED: dict[str, Any] = {
    **_EVIDENCED_BASE,
    "grand_total": {
        "value": {"amount": "118.00", "currency": "INR"},
        "page": 1,
        "source_text": "118.00",
        "confidence": "0.90",
    },
}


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
async def review_env(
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


def _write_fixture(tmp_path: Path, pdf_bytes: bytes, evidenced: dict[str, Any]) -> None:
    sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    (tmp_path / "fixtures.json").write_text(
        json.dumps(
            {
                sha256: {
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


async def _upload(
    api: AsyncClient, seeded_user: dict[str, str], pdf_bytes: bytes, filename: str
) -> dict[str, Any]:
    response = await api.post(
        "/api/documents",
        files={"file": (filename, pdf_bytes, "application/pdf")},
        data={"client_id": seeded_user["client"]},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_review_bundle_happy_path(
    review_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = review_env
    _write_fixture(tmp_path, COMPLETE_PDF, COMPLETE_EVIDENCED)
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user, COMPLETE_PDF, "bill.pdf")

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    response = await api.get(f"/api/documents/{uploaded['id']}/review-bundle")
    assert response.status_code == 200, response.text
    assert "storage_key" not in response.text
    body = response.json()

    document = body["document"]
    assert document["id"] == uploaded["id"]
    assert document["client_id"] == seeded_user["client"]
    assert document["period_id"] is None
    assert document["document_type"] == "PURCHASE_INVOICE"
    assert document["status"] == "VALIDATING"
    assert document["original_filename"] == "bill.pdf"
    assert document["sha256"] == hashlib.sha256(COMPLETE_PDF).hexdigest()

    version = body["version"]
    assert version is not None
    assert version["version_number"] == 1
    assert version["sha256"] == document["sha256"]

    extraction = body["extraction"]
    assert extraction is not None
    assert extraction["provider"] == "stub"
    assert extraction["processing_status"] == "SUCCEEDED"
    assert extraction["schema_version"] == "extraction/v1"
    assert extraction["extracted_data"]["grand_total"]["value"]["amount"] == "118.00"
    assert extraction["extracted_data"]["grand_total"]["value"]["currency"] == "INR"
    assert extraction["confidence_data"]["grand_total"] == "0.90"
    assert extraction["confidence_data"]["invoice_number"] == "0.98"

    validation = body["validation"]
    assert validation is not None
    assert validation["result"] == "PASSED"
    assert validation["rule_set_version"] == "rules/v1"
    assert validation["results"]["passed"] is True

    assert body["exceptions"] == []
    assert body["corrections"] == []

    client = body["client"]
    assert client is not None
    assert client["id"] == seeded_user["client"]
    assert client["legal_name"] == "Acme"
    assert client["display_name"] is None
    assert client["gstin"] is None
    assert client["email"] is None

    assert body["period"] is None


async def test_review_bundle_with_validation_issues(
    review_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = review_env
    # Incomplete: every required field except grand_total (VAL-001).
    _write_fixture(tmp_path, INCOMPLETE_PDF, dict(_EVIDENCED_BASE))
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user, INCOMPLETE_PDF, "bill-incomplete.pdf")

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    response = await api.get(f"/api/documents/{uploaded['id']}/review-bundle")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["document"]["status"] == "REVIEW_REQUIRED"
    assert body["extraction"] is not None
    assert body["extraction"]["processing_status"] == "SUCCEEDED"

    validation = body["validation"]
    assert validation is not None
    assert validation["result"] == "FAILED"

    assert body["exceptions"]
    assert body["exceptions"][0]["code"] == "VAL-001"
    assert body["exceptions"][0]["field"] == "grand_total"
    assert body["corrections"] == []


async def test_review_bundle_cross_tenant_and_unknown_are_404(
    review_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _settings = review_env
    await _enter_firm(api, seeded_user)

    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            other_id = str(uuid.uuid4())
            conn.execute(
                text(
                    "INSERT INTO documents (id, tenant_id, original_filename, mime_type, "
                    "storage_key, sha256, file_size_bytes) "
                    "VALUES (:id, :t, 'other.pdf', 'application/pdf', 'k', :sha, 10)"
                ),
                {"id": other_id, "t": seeded_tenants["tenant_b"], "sha": "c" * 64},
            )
    finally:
        engine.dispose()

    cross_tenant = await api.get(f"/api/documents/{other_id}/review-bundle")
    assert cross_tenant.status_code == 404, cross_tenant.text
    assert cross_tenant.json()["error"]["code"] == "NOT_FOUND"
    assert cross_tenant.json()["error"]["message"] == "Document not found."
    assert "storage_key" not in cross_tenant.text

    unknown = await api.get(f"/api/documents/{uuid.uuid4()}/review-bundle")
    assert unknown.status_code == 404, unknown.text
    assert unknown.json()["error"]["code"] == "NOT_FOUND"
    assert unknown.json()["error"]["message"] == "Document not found."


async def test_review_bundle_auditor_is_forbidden(
    review_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = review_env
    _write_fixture(tmp_path, COMPLETE_PDF, COMPLETE_EVIDENCED)
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user, COMPLETE_PDF, "bill.pdf")
    counts = _relay(test_database_url)
    assert counts["done"] == 1

    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE memberships SET role = 'AUDITOR' WHERE tenant_id = :t AND user_id = :u"
                ),
                {"t": seeded_user["tenant"], "u": seeded_user["user"]},
            )
    finally:
        engine.dispose()

    # Re-login so the auditor membership is the one resolved per request.
    await _enter_firm(api, seeded_user)
    response = await api.get(f"/api/documents/{uploaded['id']}/review-bundle")
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"
