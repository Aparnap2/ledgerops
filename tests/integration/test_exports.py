"""Exports API (T-4.4): approval-gated CSV/JSON generation and download.

Documents are seeded through the owner engine (document + version + run +
evidenced extraction + validation run). Approval is seeded as a row whose
``approved_data`` snapshot is built from the real extraction row, mirroring
what the T-4.3 approval service persists; generation must read only that
snapshot. The exports router is included here only when the application
factory has not registered it yet, so the suite runs before and after the
coordinator wires ``apps/api/main.py``.
"""

import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from tests.support import app_async_url

from apps.api.main import create_app
from apps.api.routes.documents import get_storage
from apps.api.routes.exports import router as exports_router
from backend.infrastructure.config import get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine
from backend.infrastructure.storage import LocalFileStorage
from backend.infrastructure.storage.base import StorageUnavailableError

pytestmark = pytest.mark.integration


def _owner_execute(database_url: URL, sql: str, params: dict[str, Any] | None = None) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(sql), params or {})
    finally:
        engine.dispose()


def _owner_scalar(database_url: URL, sql: str, params: dict[str, Any]) -> Any:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            return conn.execute(text(sql), params).scalar_one()
    finally:
        engine.dispose()


def _owner_row(database_url: URL, sql: str, params: dict[str, Any]) -> dict[str, Any]:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            row = conn.execute(text(sql), params).mappings().one()
    finally:
        engine.dispose()
    return dict(row)


def _evidenced_extraction() -> dict[str, Any]:
    """Evidenced extraction payload; supplier name carries a formula cell."""
    return {
        "supplier_name": {
            "value": "=2+2 hacked",
            "page": 1,
            "confidence": "0.99",
            "source_text": "=2+2 hacked",
        },
        "supplier_gstin": {"value": "32ABCDE1234F1Z5", "page": 1, "confidence": "0.95"},
        "buyer_name": {"value": "Acme Traders", "page": 1, "confidence": "0.97"},
        "invoice_number": {"value": "INV-100", "page": 1, "confidence": "0.96"},
        "invoice_date": {"value": "2026-12-01", "page": 1, "confidence": "0.90"},
        "currency": {"value": "INR", "page": None, "confidence": None},
        "taxable_value": {
            "value": {"amount": "1000.00", "currency": "INR"},
            "page": 1,
            "confidence": "0.93",
        },
        "grand_total": {
            "value": {"amount": "1180.00", "currency": "INR"},
            "page": 1,
            "confidence": "0.98",
        },
        "lines": [
            {
                "description": "Widgets",
                "quantity": "2",
                "unit_price": {"amount": "500.00", "currency": "INR"},
                "taxable_value": {"amount": "1000.00", "currency": "INR"},
            }
        ],
    }


def _seed_document(
    test_database_url: URL,
    *,
    tenant_id: str,
    client_id: str,
    reviewer_id: str,
    status: str,
    approve: bool,
) -> dict[str, str]:
    """Seed one document chain; optionally approve it with a snapshot."""
    ids = {
        "document_id": str(uuid.uuid4()),
        "document_version_id": str(uuid.uuid4()),
        "run_id": str(uuid.uuid4()),
        "extraction_id": str(uuid.uuid4()),
        "validation_run_id": str(uuid.uuid4()),
        "approval_id": str(uuid.uuid4()),
    }
    sha256 = hashlib.sha256(f"exports-api-{ids['document_id']}".encode()).hexdigest()
    storage_key = f"{tenant_id}/documents/{sha256}"
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO documents "
                    "(id, tenant_id, client_id, status, document_type, original_filename, "
                    " mime_type, storage_key, sha256, file_size_bytes) "
                    "VALUES (:id, :t, :c, :status, 'PURCHASE_INVOICE', 'bill.pdf', "
                    " 'application/pdf', :key, :sha, 1234)"
                ),
                {
                    "id": ids["document_id"],
                    "t": tenant_id,
                    "c": client_id,
                    "status": status,
                    "key": storage_key,
                    "sha": sha256,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO document_versions "
                    "(id, tenant_id, document_id, version_number, storage_key, sha256) "
                    "VALUES (:id, :t, :doc, 1, :key, :sha)"
                ),
                {
                    "id": ids["document_version_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "key": storage_key,
                    "sha": sha256,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO processing_runs "
                    "(id, tenant_id, document_id, document_version_id, status) "
                    "VALUES (:id, :t, :doc, :ver, 'SUCCEEDED')"
                ),
                {
                    "id": ids["run_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ver": ids["document_version_id"],
                },
            )
            conn.execute(
                text(
                    "INSERT INTO extractions "
                    "(id, tenant_id, document_id, document_version_id, run_id, provider, "
                    " model_name, prompt_version, schema_version, extracted_data, "
                    " confidence_data, processing_status) "
                    "VALUES (:id, :t, :doc, :ver, :run, 'stub', 'stub-fixture-v1', "
                    " 'stub-v1', 'extraction/v1', CAST(:data AS jsonb), '{}'::jsonb, 'SUCCEEDED')"
                ),
                {
                    "id": ids["extraction_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ver": ids["document_version_id"],
                    "run": ids["run_id"],
                    "data": json.dumps(_evidenced_extraction()),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO validation_runs "
                    "(id, tenant_id, document_id, extraction_id, rule_set_version, result, results) "
                    "VALUES (:id, :t, :doc, :ext, 'rules/v1', 'PASSED', '{}'::jsonb)"
                ),
                {
                    "id": ids["validation_run_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ext": ids["extraction_id"],
                },
            )
            if approve:
                # Snapshot is built from the real extraction row just seeded.
                extracted = (
                    conn.execute(
                        text(
                            "SELECT extracted_data, document_version_id FROM extractions "
                            "WHERE tenant_id = :t AND id = :id"
                        ),
                        {"t": tenant_id, "id": ids["extraction_id"]},
                    )
                    .mappings()
                    .one()
                )
                snapshot = {
                    "extraction_id": ids["extraction_id"],
                    "document_version_id": str(extracted["document_version_id"]),
                    "validation_run_id": ids["validation_run_id"],
                    "ruleset_version": "rules/v1",
                    "extraction": extracted["extracted_data"],
                    "corrections_applied": [],
                    "document": {"id": ids["document_id"], "status": status},
                }
                conn.execute(
                    text(
                        "INSERT INTO approvals "
                        "(id, tenant_id, document_id, reviewer_id, decision, comments, "
                        " approved_data, extraction_id, validation_run_id) "
                        "VALUES (:id, :t, :doc, :reviewer, 'APPROVE', "
                        " 'approved for export tests', CAST(:snapshot AS jsonb), :ext, :run)"
                    ),
                    {
                        "id": ids["approval_id"],
                        "t": tenant_id,
                        "doc": ids["document_id"],
                        "reviewer": reviewer_id,
                        "snapshot": json.dumps(snapshot),
                        "ext": ids["extraction_id"],
                        "run": ids["validation_run_id"],
                    },
                )
    finally:
        engine.dispose()
    return ids


@pytest.fixture()
def firm(seeded_user: dict[str, str], test_database_url: URL) -> Iterator[dict[str, str]]:
    """The seeded OWNER tenant, with export/approval rows cleaned up."""
    yield seeded_user
    tenant = seeded_user["tenant"]
    _owner_execute(test_database_url, "DELETE FROM exports WHERE tenant_id = :t", {"t": tenant})
    _owner_execute(test_database_url, "DELETE FROM approvals WHERE tenant_id = :t", {"t": tenant})
    _owner_execute(
        test_database_url, "DELETE FROM validation_runs WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(test_database_url, "DELETE FROM extractions WHERE tenant_id = :t", {"t": tenant})
    _owner_execute(
        test_database_url, "DELETE FROM audit_events WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(
        test_database_url, "DELETE FROM idempotency_keys WHERE tenant_id = :t", {"t": tenant}
    )


@pytest.fixture()
async def exports_api(
    test_database_url: URL, tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, LocalFileStorage, Path]]:
    """API client with a shared local storage backend under ``tmp_path``."""
    storage_root = tmp_path / "storage"
    storage = LocalFileStorage(storage_root)
    settings = get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False),
            "local_storage_root": str(storage_root),
        }
    )
    configure_engine(settings.database_url)
    app = create_app(settings)
    if not any(getattr(route, "path", None) == "/api/exports/{export_id}" for route in app.routes):
        app.include_router(exports_router)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://api.local",
        ) as client:
            yield client, storage, storage_root
    finally:
        await dispose_engine()


async def _login(api: AsyncClient, firm: dict[str, str]) -> None:
    login = await api.post(
        "/api/auth/login", json={"email": firm["email"], "password": firm["password"]}
    )
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": firm["tenant"]})
    assert selected.status_code == 200, selected.text


def _seed_approved(test_database_url: URL, firm: dict[str, str]) -> dict[str, str]:
    return _seed_document(
        test_database_url,
        tenant_id=firm["tenant"],
        client_id=firm["client"],
        reviewer_id=firm["user"],
        status="APPROVED",
        approve=True,
    )


def _document_status(test_database_url: URL, document_id: str) -> str:
    return str(
        _owner_scalar(
            test_database_url,
            "SELECT status FROM documents WHERE id = :id",
            {"id": document_id},
        )
    )


def _export_count(test_database_url: URL, tenant_id: str, document_id: str) -> int:
    return int(
        _owner_scalar(
            test_database_url,
            "SELECT count(*) FROM exports WHERE tenant_id = :t AND document_id = :d",
            {"t": tenant_id, "d": document_id},
        )
    )


async def _failing_put_bytes(*args: Any, **kwargs: Any) -> Any:
    raise StorageUnavailableError("boom-storage-down")


async def test_unapproved_document_export_is_403_and_creates_no_row(
    exports_api: tuple[AsyncClient, LocalFileStorage, Path],
    firm: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _storage, _root = exports_api
    seeded = _seed_document(
        test_database_url,
        tenant_id=firm["tenant"],
        client_id=firm["client"],
        reviewer_id=firm["user"],
        status="VALIDATING",
        approve=False,
    )
    await _login(api, firm)

    response = await api.post(
        f"/api/documents/{seeded['document_id']}/exports",
        json={"format": "CSV"},
        headers={"Idempotency-Key": f"exp-{uuid.uuid4().hex}"},
    )

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "APPROVAL_REQUIRED"
    assert _export_count(test_database_url, firm["tenant"], seeded["document_id"]) == 0
    assert _document_status(test_database_url, seeded["document_id"]) == "VALIDATING"


async def test_missing_idempotency_key_is_422(
    exports_api: tuple[AsyncClient, LocalFileStorage, Path],
    firm: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _storage, _root = exports_api
    seeded = _seed_approved(test_database_url, firm)
    await _login(api, firm)

    response = await api.post(
        f"/api/documents/{seeded['document_id']}/exports", json={"format": "CSV"}
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _export_count(test_database_url, firm["tenant"], seeded["document_id"]) == 0


async def test_approved_csv_export_succeeds_neutralizes_and_exports_document(
    exports_api: tuple[AsyncClient, LocalFileStorage, Path],
    firm: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _storage, storage_root = exports_api
    seeded = _seed_approved(test_database_url, firm)
    await _login(api, firm)

    response = await api.post(
        f"/api/documents/{seeded['document_id']}/exports",
        json={"format": "CSV", "approval_id": seeded["approval_id"]},
        headers={"Idempotency-Key": f"exp-csv-{uuid.uuid4().hex}"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "SUCCEEDED"
    assert body["format"] == "CSV"
    assert body["document_id"] == seeded["document_id"]
    assert body["approval_id"] == seeded["approval_id"]
    assert len(body["content_hash"]) == 64
    assert body["storage_key"] == f"{firm['tenant']}/exports/{body['id']}.csv"
    assert _document_status(test_database_url, seeded["document_id"]) == "EXPORTED"

    artifact = (storage_root / body["storage_key"]).read_bytes()
    assert hashlib.sha256(artifact).hexdigest() == body["content_hash"]
    text_body = artifact.decode("utf-8")
    assert "field,grand_total,1180.00,1,0.98" in text_body
    assert "'=2+2 hacked" in text_body
    assert "\n=2+2 hacked" not in text_body
    assert "line,lines[0].description,Widgets" in text_body

    detail = await api.get(f"/api/exports/{body['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == body["id"]

    audit_count = _owner_scalar(
        test_database_url,
        "SELECT count(*) FROM audit_events WHERE tenant_id = :t "
        "AND action = 'export.completed' AND resource_id = :id",
        {"t": firm["tenant"], "id": body["id"]},
    )
    assert audit_count == 1

    downloaded = await api.get(f"/api/exports/{body['id']}/download")
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == artifact
    assert "attachment" in downloaded.headers["content-disposition"]


async def test_json_export_is_deterministic_for_same_snapshot(
    exports_api: tuple[AsyncClient, LocalFileStorage, Path],
    firm: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _storage, storage_root = exports_api
    seeded = _seed_approved(test_database_url, firm)
    await _login(api, firm)
    url = f"/api/documents/{seeded['document_id']}/exports"

    first = await api.post(
        url,
        json={"format": "JSON"},
        headers={"Idempotency-Key": f"exp-json-1-{uuid.uuid4().hex}"},
    )
    assert first.status_code == 201, first.text
    first_body = first.json()
    first_bytes = (storage_root / first_body["storage_key"]).read_bytes()
    parsed = json.loads(first_bytes)
    assert parsed["extraction"]["grand_total"]["value"]["amount"] == "1180.00"
    assert parsed["extraction_id"] == seeded["extraction_id"]
    assert _document_status(test_database_url, seeded["document_id"]) == "EXPORTED"

    # A second operator export of the same approved snapshot: reset the
    # document to APPROVED (owner SQL) since a fresh key on an EXPORTED
    # document is correctly refused by the service.
    _owner_execute(
        test_database_url,
        "UPDATE documents SET status = 'APPROVED' WHERE id = :id",
        {"id": seeded["document_id"]},
    )
    second = await api.post(
        url,
        json={"format": "JSON"},
        headers={"Idempotency-Key": f"exp-json-2-{uuid.uuid4().hex}"},
    )
    assert second.status_code == 201, second.text
    second_body = second.json()
    second_bytes = (storage_root / second_body["storage_key"]).read_bytes()

    assert second_body["id"] != first_body["id"]
    assert second_body["content_hash"] == first_body["content_hash"]
    assert second_bytes == first_bytes
    assert _export_count(test_database_url, firm["tenant"], seeded["document_id"]) == 2


async def test_duplicate_idempotency_key_replays_same_export(
    exports_api: tuple[AsyncClient, LocalFileStorage, Path],
    firm: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _storage, _root = exports_api
    seeded = _seed_approved(test_database_url, firm)
    await _login(api, firm)
    url = f"/api/documents/{seeded['document_id']}/exports"
    headers = {"Idempotency-Key": f"exp-dup-{uuid.uuid4().hex}"}

    first = await api.post(url, json={"format": "CSV"}, headers=headers)
    assert first.status_code == 201, first.text

    second = await api.post(url, json={"format": "CSV"}, headers=headers)
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]
    assert _export_count(test_database_url, firm["tenant"], seeded["document_id"]) == 1


async def test_storage_failure_marks_failed_then_same_key_retry_succeeds(
    exports_api: tuple[AsyncClient, LocalFileStorage, Path],
    firm: dict[str, str],
    test_database_url: URL,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, storage, _root = exports_api
    seeded = _seed_approved(test_database_url, firm)
    await _login(api, firm)
    url = f"/api/documents/{seeded['document_id']}/exports"
    headers = {"Idempotency-Key": f"exp-fail-{uuid.uuid4().hex}"}

    monkeypatch.setattr(storage, "put_bytes", _failing_put_bytes)
    failed = await api.post(url, json={"format": "CSV"}, headers=headers)
    assert failed.status_code == 502, failed.text
    error = failed.json()["error"]
    assert error["code"] == "EXPORT_FAILED"
    export_id = error["details"]["export_id"]

    row = _owner_row(
        test_database_url,
        "SELECT status, error FROM exports WHERE tenant_id = :t AND id = :id",
        {"t": firm["tenant"], "id": export_id},
    )
    assert row["status"] == "FAILED"
    assert "boom-storage-down" in str(row["error"])
    assert _document_status(test_database_url, seeded["document_id"]) == "APPROVED"

    not_ready = await api.get(f"/api/exports/{export_id}/download")
    assert not_ready.status_code == 409, not_ready.text
    assert not_ready.json()["error"]["code"] == "EXPORT_NOT_READY"

    monkeypatch.undo()
    retried = await api.post(url, json={"format": "CSV"}, headers=headers)
    assert retried.status_code == 200, retried.text
    assert retried.json()["id"] == export_id
    assert retried.json()["status"] == "SUCCEEDED"
    assert _document_status(test_database_url, seeded["document_id"]) == "EXPORTED"
    assert _export_count(test_database_url, firm["tenant"], seeded["document_id"]) == 1


async def test_download_of_failed_export_is_409(
    exports_api: tuple[AsyncClient, LocalFileStorage, Path],
    firm: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _storage, _root = exports_api
    seeded = _seed_approved(test_database_url, firm)
    export_id = str(uuid.uuid4())
    _owner_execute(
        test_database_url,
        "INSERT INTO exports "
        "(id, tenant_id, document_id, approval_id, export_format, status, "
        " idempotency_key, error) "
        "VALUES (:id, :t, :doc, :approval, 'CSV', 'FAILED', :key, 'earlier failure')",
        {
            "id": export_id,
            "t": firm["tenant"],
            "doc": seeded["document_id"],
            "approval": seeded["approval_id"],
            "key": f"exp-seeded-failed-{uuid.uuid4().hex}",
        },
    )
    await _login(api, firm)

    detail = await api.get(f"/api/exports/{export_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == "FAILED"

    response = await api.get(f"/api/exports/{export_id}/download")
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "EXPORT_NOT_READY"


async def test_cross_tenant_export_and_download_are_404(
    exports_api: tuple[AsyncClient, LocalFileStorage, Path],
    firm: dict[str, str],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
) -> None:
    api, _storage, _root = exports_api
    other = _seed_document(
        test_database_url,
        tenant_id=seeded_tenants["tenant_b"],
        client_id=seeded_tenants["client_b"],
        reviewer_id=seeded_tenants["user_b"],
        status="APPROVED",
        approve=True,
    )
    other_export_id = str(uuid.uuid4())
    _owner_execute(
        test_database_url,
        "INSERT INTO exports "
        "(id, tenant_id, document_id, approval_id, export_format, storage_key, "
        " content_hash, status, idempotency_key) "
        "VALUES (:id, :t, :doc, :approval, 'CSV', :key, :hash, 'SUCCEEDED', :idem)",
        {
            "id": other_export_id,
            "t": seeded_tenants["tenant_b"],
            "doc": other["document_id"],
            "approval": other["approval_id"],
            "key": f"{seeded_tenants['tenant_b']}/exports/{other_export_id}.csv",
            "hash": "0" * 64,
            "idem": f"exp-other-{uuid.uuid4().hex}",
        },
    )
    try:
        await _login(api, firm)

        created = await api.post(
            f"/api/documents/{other['document_id']}/exports",
            json={"format": "CSV"},
            headers={"Idempotency-Key": f"exp-x-{uuid.uuid4().hex}"},
        )
        assert created.status_code == 404, created.text

        detail = await api.get(f"/api/exports/{other_export_id}")
        assert detail.status_code == 404, detail.text
        assert other_export_id not in detail.text

        downloaded = await api.get(f"/api/exports/{other_export_id}/download")
        assert downloaded.status_code == 404, downloaded.text
        assert other_export_id not in downloaded.text
    finally:
        _owner_execute(
            test_database_url,
            "DELETE FROM exports WHERE tenant_id = :t",
            {"t": seeded_tenants["tenant_b"]},
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM approvals WHERE tenant_id = :t",
            {"t": seeded_tenants["tenant_b"]},
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM validation_runs WHERE tenant_id = :t",
            {"t": seeded_tenants["tenant_b"]},
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM extractions WHERE tenant_id = :t",
            {"t": seeded_tenants["tenant_b"]},
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM audit_events WHERE tenant_id = :t",
            {"t": seeded_tenants["tenant_b"]},
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM documents WHERE tenant_id = :t",
            {"t": seeded_tenants["tenant_b"]},
        )
