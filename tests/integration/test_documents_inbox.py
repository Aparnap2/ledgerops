"""Document inbox API: filters, pagination, detail bundle, download."""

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


@asynccontextmanager
async def _client(
    test_database_url: URL, tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, Path]]:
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
            yield client, tmp_path / "storage"
    finally:
        await dispose_engine()


@pytest.fixture()
async def inbox_api(
    test_database_url: URL, seeded_user: dict[str, str], tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, Path]]:
    async with _client(test_database_url, tmp_path) as ctx:
        yield ctx


async def _enter_firm(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    login = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    assert selected.status_code == 200, selected.text


async def _upload(api: AsyncClient, seeded_user: dict[str, str], marker: str) -> dict:
    response = await api.post(
        "/api/documents",
        files={
            "file": (
                f"bill-{marker}.pdf",
                f"%PDF-1.7\n{marker}\n".encode(),
                "application/pdf",
            )
        },
        data={"client_id": seeded_user["client"], "document_type": "PURCHASE_INVOICE"},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_list_filters_and_pagination(
    inbox_api: tuple[AsyncClient, Path],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _root = inbox_api
    await _enter_firm(api, seeded_user)
    first = await _upload(api, seeded_user, "one")
    second = await _upload(api, seeded_user, "two")
    third = await _upload(api, seeded_user, "three")

    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE documents SET status = 'FAILED' WHERE id = :id"), {"id": third["id"]}
        )
    engine.dispose()

    all_docs = await api.get("/api/documents")
    assert all_docs.status_code == 200, all_docs.text
    assert {d["id"] for d in all_docs.json()["items"]} == {
        first["id"],
        second["id"],
        third["id"],
    }

    by_client = await api.get("/api/documents", params={"client_id": seeded_user["client"]})
    assert len(by_client.json()["items"]) == 3

    by_status = await api.get("/api/documents", params={"status": "FAILED"})
    assert [d["id"] for d in by_status.json()["items"]] == [third["id"]]

    by_type = await api.get("/api/documents", params={"document_type": "PURCHASE_INVOICE"})
    assert len(by_type.json()["items"]) == 3
    by_type_none = await api.get("/api/documents", params={"document_type": "SALES_INVOICE"})
    assert by_type_none.json()["items"] == []

    future = await api.get("/api/documents", params={"received_from": "2999-01-01T00:00:00Z"})
    assert future.json()["items"] == []

    page1 = await api.get("/api/documents", params={"limit": 2})
    cursor = page1.json()["next_cursor"]
    assert cursor is not None
    page2 = await api.get("/api/documents", params={"limit": 2, "cursor": cursor})
    ids = [d["id"] for d in page1.json()["items"]] + [d["id"] for d in page2.json()["items"]]
    assert sorted(ids) == sorted([first["id"], second["id"], third["id"]])
    assert page2.json()["next_cursor"] is None


async def test_invalid_status_filter_is_422(
    inbox_api: tuple[AsyncClient, Path], seeded_user: dict[str, str]
) -> None:
    api, _root = inbox_api
    await _enter_firm(api, seeded_user)

    response = await api.get("/api/documents", params={"status": "BOGUS"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_detail_bundle_includes_versions_and_latest_run(
    inbox_api: tuple[AsyncClient, Path], seeded_user: dict[str, str]
) -> None:
    api, _root = inbox_api
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user, "detail")

    detail = await api.get(f"/api/documents/{uploaded['id']}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["id"] == uploaded["id"]
    assert len(body["versions"]) == 1
    assert body["versions"][0]["version_number"] == 1
    assert body["versions"][0]["sha256"] == uploaded["sha256"]
    assert body["latest_run"] is not None
    assert body["latest_run"]["status"] == "QUEUED"

    versions = await api.get(f"/api/documents/{uploaded['id']}/versions")
    assert versions.status_code == 200
    assert [v["version_number"] for v in versions.json()] == [1]


async def test_cross_tenant_documents_are_invisible(
    inbox_api: tuple[AsyncClient, Path],
    seeded_user: dict[str, str],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _root = inbox_api
    await _enter_firm(api, seeded_user)

    engine = create_engine(test_database_url)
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
    engine.dispose()

    listing = await api.get("/api/documents")
    assert other_id not in {d["id"] for d in listing.json()["items"]}
    detail = await api.get(f"/api/documents/{other_id}")
    assert detail.status_code == 404
    download = await api.get(f"/api/documents/{other_id}/download")
    assert download.status_code == 404


async def test_download_streams_bytes_and_requires_permission(
    inbox_api: tuple[AsyncClient, Path],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _root = inbox_api
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user, "downloadable")

    response = await api.get(f"/api/documents/{uploaded['id']}/download")
    assert response.status_code == 200, response.text
    assert response.content == b"%PDF-1.7\ndownloadable\n"
    assert "attachment" in response.headers["content-disposition"]
    assert "bill-downloadable.pdf" in response.headers["content-disposition"]

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        audit_count = conn.execute(
            text(
                "SELECT count(*) FROM audit_events WHERE tenant_id = :t "
                "AND action = 'document.downloaded'"
            ),
            {"t": seeded_user["tenant"]},
        ).scalar_one()
    engine.dispose()
    assert audit_count == 1

    # Auditor cannot view documents at all.
    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE memberships SET role = 'AUDITOR' WHERE tenant_id = :t AND user_id = :u"),
            {"t": seeded_user["tenant"], "u": seeded_user["user"]},
        )
    engine.dispose()

    assert (await api.get(f"/api/documents/{uploaded['id']}/download")).status_code == 403
    assert (await api.get("/api/documents")).status_code == 403
