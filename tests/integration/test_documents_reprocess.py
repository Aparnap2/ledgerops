"""Safe reprocessing: FAILED-only reset, one active run under concurrency."""

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from tests.support import app_async_url

from apps.api.main import create_app
from backend.infrastructure.config import get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine

pytestmark = pytest.mark.integration

PDF_BYTES = b"%PDF-1.7\nreprocess-test-body\n"
PDF_SHA256 = hashlib.sha256(PDF_BYTES).hexdigest()


@asynccontextmanager
async def _client(test_database_url: URL, tmp_path: Path) -> AsyncIterator[AsyncClient]:
    settings = get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False),
            "local_storage_root": str(tmp_path / "storage"),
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
            yield client
    finally:
        await dispose_engine()


@pytest.fixture()
async def api_env(
    test_database_url: URL, seeded_user: dict[str, str], tmp_path: Path
) -> AsyncIterator[AsyncClient]:
    async with _client(test_database_url, tmp_path) as client:
        yield client


async def _enter_firm(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    login = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    assert selected.status_code == 200, selected.text


async def _upload_failed(
    api: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> str:
    await _enter_firm(api, seeded_user)
    uploaded = await api.post(
        "/api/documents",
        files={"file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        data={"client_id": seeded_user["client"]},
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["id"]

    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE documents SET status = 'FAILED' WHERE id = :id"),
            {"id": document_id},
        )
    engine.dispose()
    return document_id


def _db_value(test_database_url: URL, sql: str, params: dict[str, object]) -> object:
    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        value = conn.execute(text(sql), params).scalar_one()
    engine.dispose()
    return value


async def test_reprocess_failed_document_resets_and_enqueues_one_run(
    api_env: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    document_id = await _upload_failed(api_env, seeded_user, test_database_url)

    response = await api_env.post(f"/api/documents/{document_id}/reprocess")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["run_status"] == "QUEUED"
    assert body["document"]["status"] == "RECEIVED"
    run_id = body["run_id"]

    assert (
        _db_value(
            test_database_url,
            "SELECT status FROM processing_runs WHERE id = :id",
            {"id": run_id},
        )
        == "QUEUED"
    )
    assert (
        _db_value(
            test_database_url,
            "SELECT count(*) FROM outbox_events WHERE aggregate_id = :id "
            "AND event_type = 'document.reprocess_requested'",
            {"id": document_id},
        )
        == 1
    )
    # The upload's initial QUEUED run was superseded by the reprocess.
    assert (
        _db_value(
            test_database_url,
            "SELECT count(*) FROM processing_runs WHERE document_id = :id AND status = 'SUPERSEDED'",
            {"id": document_id},
        )
        == 1
    )


async def test_reprocess_rejected_for_non_failed_status(
    api_env: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_env, seeded_user)
    uploaded = await api_env.post(
        "/api/documents",
        files={"file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        data={"client_id": seeded_user["client"]},
    )
    document_id = uploaded.json()["id"]

    response = await api_env.post(f"/api/documents/{document_id}/reprocess")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_TRANSITION"


async def test_concurrent_reprocess_creates_exactly_one_active_run(
    api_env: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    document_id = await _upload_failed(api_env, seeded_user, test_database_url)

    responses = await asyncio.gather(
        *[api_env.post(f"/api/documents/{document_id}/reprocess") for _ in range(5)]
    )

    statuses = sorted(r.status_code for r in responses)
    assert statuses == [201, 409, 409, 409, 409]
    assert (
        _db_value(
            test_database_url,
            "SELECT count(*) FROM processing_runs WHERE document_id = :id "
            "AND status IN ('QUEUED', 'RUNNING')",
            {"id": document_id},
        )
        == 1
    )
    assert (
        _db_value(
            test_database_url,
            "SELECT count(*) FROM outbox_events WHERE aggregate_id = :id "
            "AND event_type = 'document.reprocess_requested'",
            {"id": document_id},
        )
        == 1
    )


async def test_reprocess_cross_tenant_document_is_404(
    api_env: AsyncClient, seeded_user: dict[str, str], seeded_tenants: dict[str, str]
) -> None:
    await _enter_firm(api_env, seeded_user)

    response = await api_env.post(f"/api/documents/{seeded_tenants['client_b']}/reprocess")

    assert response.status_code == 404


async def test_unknown_document_id_is_404(
    api_env: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_env, seeded_user)

    response = await api_env.post(f"/api/documents/{uuid.uuid4()}/reprocess")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
