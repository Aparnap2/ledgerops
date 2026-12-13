"""Secure document upload: intake cases from spec §12.2 plus compensation."""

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
from apps.api.routes.documents import get_malware_scanner
from backend.application.services.scanning import ScanResult
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine
from backend.infrastructure.storage import build_content_key

pytestmark = pytest.mark.integration

PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\nfake-pdf-body\nendstream\n"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF_SHA256 = hashlib.sha256(PDF_BYTES).hexdigest()


@asynccontextmanager
async def _client(
    test_database_url: URL, tmp_path: Path, scanner: object | None = None
) -> AsyncIterator[tuple[AsyncClient, Settings, Path]]:
    settings = get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False),
            "local_storage_root": str(tmp_path / "storage"),
            "max_document_bytes": 4096,
        }
    )
    configure_engine(settings.database_url)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    if scanner is not None:
        app.dependency_overrides[get_malware_scanner] = lambda: scanner
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://api.local",
        ) as client:
            yield client, settings, tmp_path / "storage"
    finally:
        await dispose_engine()


@pytest.fixture()
async def upload_api(
    test_database_url: URL, seeded_user: dict[str, str], tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, Settings, Path]]:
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


def _upload(api: AsyncClient, seeded_user: dict[str, str], **overrides: object):
    payload = {
        "files": {"file": overrides.get("file", ("bill.pdf", PDF_BYTES, "application/pdf"))},
        "data": {"client_id": seeded_user["client"]},
    }
    payload["data"].update(overrides.get("data", {}))
    headers = overrides.get("headers")
    return api.post("/api/documents", headers=headers, **payload)  # type: ignore[arg-type]


def _count_documents(database_url: URL, tenant_id: str) -> int:
    engine = create_engine(database_url)
    with engine.connect() as conn:
        count = conn.execute(
            text("SELECT count(*) FROM documents WHERE tenant_id = :t"), {"t": tenant_id}
        ).scalar_one()
    engine.dispose()
    return int(count)


async def test_valid_pdf_upload_creates_document_version_audit_and_outbox(
    upload_api: tuple[AsyncClient, Settings, Path],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _settings, storage_root = upload_api
    await _enter_firm(api, seeded_user)

    response = await _upload(api, seeded_user)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "RECEIVED"
    assert body["mime_type"] == "application/pdf"
    assert body["sha256"] == PDF_SHA256
    assert body["file_size_bytes"] == len(PDF_BYTES)
    assert body["duplicate"] is False

    final_key = build_content_key(uuid.UUID(seeded_user["tenant"]), PDF_SHA256)
    stored = storage_root / final_key
    assert stored.is_file()
    assert stored.read_bytes() == PDF_BYTES

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        version_count = conn.execute(
            text("SELECT count(*) FROM document_versions WHERE document_id = :id"),
            {"id": body["id"]},
        ).scalar_one()
        audit_count = conn.execute(
            text(
                "SELECT count(*) FROM audit_events WHERE tenant_id = :t "
                "AND action = 'document.uploaded'"
            ),
            {"t": seeded_user["tenant"]},
        ).scalar_one()
        outbox_count = conn.execute(
            text(
                "SELECT count(*) FROM outbox_events WHERE tenant_id = :t "
                "AND event_type = 'document.uploaded'"
            ),
            {"t": seeded_user["tenant"]},
        ).scalar_one()
    engine.dispose()
    assert (version_count, audit_count, outbox_count) == (1, 1, 1)


async def test_unsupported_extension_rejected(
    upload_api: tuple[AsyncClient, Settings, Path], seeded_user: dict[str, str]
) -> None:
    api, _, _root = upload_api
    await _enter_firm(api, seeded_user)

    response = await _upload(api, seeded_user, file=("evil.exe", PDF_BYTES, "application/pdf"))

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "UNSUPPORTED_MEDIA_TYPE"


async def test_mime_mismatch_rejected(
    upload_api: tuple[AsyncClient, Settings, Path], seeded_user: dict[str, str]
) -> None:
    api, _, _root = upload_api
    await _enter_firm(api, seeded_user)

    response = await _upload(api, seeded_user, file=("bill.pdf", PNG_BYTES, "application/pdf"))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "MIME_MISMATCH"


async def test_empty_file_rejected(
    upload_api: tuple[AsyncClient, Settings, Path], seeded_user: dict[str, str]
) -> None:
    api, _, _root = upload_api
    await _enter_firm(api, seeded_user)

    response = await _upload(api, seeded_user, file=("bill.pdf", b"", "application/pdf"))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "EMPTY_FILE"


async def test_oversized_file_rejected(
    upload_api: tuple[AsyncClient, Settings, Path], seeded_user: dict[str, str]
) -> None:
    api, _, _root = upload_api
    await _enter_firm(api, seeded_user)
    oversized = PDF_BYTES + b"x" * 5000

    response = await _upload(api, seeded_user, file=("bill.pdf", oversized, "application/pdf"))

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "FILE_TOO_LARGE"


async def test_cross_tenant_client_is_404(
    upload_api: tuple[AsyncClient, Settings, Path],
    seeded_user: dict[str, str],
    seeded_tenants: dict[str, str],
) -> None:
    api, _, _root = upload_api
    await _enter_firm(api, seeded_user)

    response = await _upload(api, seeded_user, data={"client_id": seeded_tenants["client_b"]})

    assert response.status_code == 404


async def test_duplicate_content_identified(
    upload_api: tuple[AsyncClient, Settings, Path],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _, _root = upload_api
    await _enter_firm(api, seeded_user)

    first = await _upload(api, seeded_user)
    second = await _upload(api, seeded_user)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["duplicate"] is True
    assert _count_documents(test_database_url, seeded_user["tenant"]) == 1


async def test_idempotent_replay_returns_original_document(
    upload_api: tuple[AsyncClient, Settings, Path],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _, _root = upload_api
    await _enter_firm(api, seeded_user)
    headers = {"Idempotency-Key": f"upload-{uuid.uuid4().hex}"}

    first = await _upload(api, seeded_user, headers=headers)
    second = await _upload(api, seeded_user, headers=headers)

    assert first.status_code == 201, first.text
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]
    assert _count_documents(test_database_url, seeded_user["tenant"]) == 1


async def test_db_failure_after_move_compensates_storage(
    upload_api: tuple[AsyncClient, Settings, Path],
    seeded_user: dict[str, str],
    test_database_url: URL,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, _settings, storage_root = upload_api
    await _enter_firm(api, seeded_user)

    async def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("outbox insert exploded")

    monkeypatch.setattr("backend.application.services.documents.outbox.enqueue", _boom)

    response = await _upload(api, seeded_user)

    assert response.status_code == 500
    assert _count_documents(test_database_url, seeded_user["tenant"]) == 0
    # Neither the final object nor the staging object survives.
    leftovers = [p for p in storage_root.rglob("*") if p.is_file()]
    assert leftovers == []


class _RejectingScanner:
    async def scan(self, storage_key: str, sha256: str) -> ScanResult:
        return ScanResult(status="infected", detail="EICAR test file")


async def test_malware_scan_quarantines_upload(
    test_database_url: URL, seeded_user: dict[str, str], tmp_path: Path
) -> None:
    async with _client(test_database_url, tmp_path, scanner=_RejectingScanner()) as (
        api,
        _settings,
        storage_root,
    ):
        await _enter_firm(api, seeded_user)
        response = await _upload(api, seeded_user)

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "MALWARE_DETECTED"
        assert _count_documents(test_database_url, seeded_user["tenant"]) == 0
        assert [p for p in storage_root.rglob("*") if p.is_file()] == []


async def test_auditor_role_cannot_upload(
    upload_api: tuple[AsyncClient, Settings, Path],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _, _root = upload_api
    await _enter_firm(api, seeded_user)

    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE memberships SET role = 'AUDITOR' WHERE tenant_id = :t AND user_id = :u"),
            {"t": seeded_user["tenant"], "u": seeded_user["user"]},
        )
    engine.dispose()

    response = await _upload(api, seeded_user)
    assert response.status_code == 403


async def test_intake_consumer_is_idempotent_under_redelivery(
    upload_api: tuple[AsyncClient, Settings, Path],
    seeded_user: dict[str, str],
    test_database_url: URL,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.support import app_engine_url

    from apps.worker.document_tasks import process_intake

    api, _settings, _root = upload_api
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["id"]

    monkeypatch.setattr(
        "apps.worker.document_tasks.resolve_sync_app_url",
        lambda: app_engine_url(test_database_url).render_as_string(hide_password=False),
    )

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        outbox_row = conn.execute(
            text(
                "SELECT id, correlation_id, payload FROM outbox_events "
                "WHERE event_type = 'document.uploaded' ORDER BY created_at DESC LIMIT 1"
            )
        ).one()
    engine.dispose()

    event = {
        "event_id": str(outbox_row.id),
        "tenant_id": seeded_user["tenant"],
        "aggregate_id": document_id,
        "correlation_id": outbox_row.correlation_id,
        "payload": outbox_row.payload,
    }

    first = process_intake(event)
    second = process_intake(event)
    assert first == {"processed": True}
    assert second == {"duplicate": True}

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        audit_count = conn.execute(
            text(
                "SELECT count(*) FROM audit_events WHERE tenant_id = :t "
                "AND action = 'document.intake_started' AND resource_id = :doc"
            ),
            {"t": seeded_user["tenant"], "doc": document_id},
        ).scalar_one()
    engine.dispose()
    assert audit_count == 1
