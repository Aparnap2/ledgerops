"""API-boundary chaos (T-6.2, spec §12.3): export outage, duplicate email
response, storage down on upload.

Export outage asserts the *documented* service invariant
(``backend.application.use_cases.exports.service``): a storage failure
commits the export row as FAILED (with an ``export.failed`` audit), clears
the idempotency claim for same-key retry, leaves the document APPROVED —
never falsely EXPORTED — and stores no artifact. A serialization failure
before the storage call rolls the whole transaction back: no export row at
all and the document unchanged.
"""

import hashlib
import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from tests.integration.chaos.conftest import enter_firm, owner_scalar, upload_pdf

from backend.infrastructure.storage.base import StorageUnavailableError
from backend.infrastructure.storage.local import LocalFileStorage

pytestmark = pytest.mark.integration


def _owner_execute(database_url: URL, sql: str, params: dict[str, Any] | None = None) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(sql), params or {})
    finally:
        engine.dispose()


def _owner_rows(database_url: URL, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
    finally:
        engine.dispose()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Case 9: storage down on upload
# ---------------------------------------------------------------------------


async def test_storage_down_on_upload_leaves_no_orphan_rows(
    chaos_env: tuple[AsyncClient, Any, Any, Any],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§12.3 'Upload then database failure -> no orphaned business record'
    (storage-down mirror): put_stream raises StorageUnavailableError, so the
    upload intake surfaces an error and persists NO documents /
    document_versions / processing_runs / outbox rows and no files. The
    same bytes upload cleanly once storage is healthy (no ghost duplicate).
    """
    api, _settings, _handler, _ocr = chaos_env
    await enter_firm(api, seeded_user)

    async def _failing_put_stream(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise StorageUnavailableError("chaos storage down")

    monkeypatch.setattr(LocalFileStorage, "put_stream", _failing_put_stream)

    response = await api.post(
        "/api/documents",
        files={"file": ("bill.pdf", b"%PDF-chaos-upload", "application/pdf")},
        data={"client_id": seeded_user["client"]},
    )
    assert response.status_code >= 500, response.text

    tenant = seeded_user["tenant"]
    assert (
        owner_scalar(
            test_database_url, "SELECT count(*) FROM documents WHERE tenant_id = :t", {"t": tenant}
        )
        == 0
    )
    assert (
        owner_scalar(
            test_database_url,
            "SELECT count(*) FROM document_versions WHERE tenant_id = :t",
            {"t": tenant},
        )
        == 0
    )
    assert (
        owner_scalar(
            test_database_url,
            "SELECT count(*) FROM processing_runs WHERE tenant_id = :t",
            {"t": tenant},
        )
        == 0
    )
    assert (
        owner_scalar(
            test_database_url,
            "SELECT count(*) FROM outbox_events WHERE tenant_id = :t AND "
            "event_type = 'document.uploaded'",
            {"t": tenant},
        )
        == 0
    )
    storage_root = tmp_path / "storage"
    leftovers = [p for p in storage_root.rglob("*") if p.is_file()]
    assert leftovers == []

    monkeypatch.undo()
    uploaded = await upload_pdf(api, seeded_user)
    assert uploaded["status"] == "RECEIVED"
    assert (
        owner_scalar(
            test_database_url, "SELECT count(*) FROM documents WHERE tenant_id = :t", {"t": tenant}
        )
        == 1
    )


# ---------------------------------------------------------------------------
# Case 7: export outage (approved-document seed mirrors test_exports.py)
# ---------------------------------------------------------------------------


def _evidenced_extraction() -> dict[str, Any]:
    return {
        "supplier_name": {"value": "Acme Supplies", "page": 1, "confidence": "0.99"},
        "buyer_name": {"value": "Acme Traders", "page": 1, "confidence": "0.97"},
        "invoice_number": {"value": "INV-100", "page": 1, "confidence": "0.96"},
        "invoice_date": {"value": "2026-12-01", "page": 1, "confidence": "0.90"},
        "grand_total": {
            "value": {"amount": "1180.00", "currency": "INR"},
            "page": 1,
            "confidence": "0.98",
        },
    }


def _seed_approved(test_database_url: URL, firm: dict[str, str]) -> dict[str, str]:
    ids = {
        "document_id": str(uuid.uuid4()),
        "document_version_id": str(uuid.uuid4()),
        "run_id": str(uuid.uuid4()),
        "extraction_id": str(uuid.uuid4()),
        "validation_run_id": str(uuid.uuid4()),
        "approval_id": str(uuid.uuid4()),
    }
    sha256 = hashlib.sha256(f"chaos-exports-{ids['document_id']}".encode()).hexdigest()
    storage_key = f"{firm['tenant']}/documents/{sha256}"
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO documents "
                    "(id, tenant_id, client_id, status, document_type, original_filename, "
                    " mime_type, storage_key, sha256, file_size_bytes) "
                    "VALUES (:id, :t, :c, 'APPROVED', 'PURCHASE_INVOICE', 'bill.pdf', "
                    " 'application/pdf', :key, :sha, 1234)"
                ),
                {
                    "id": ids["document_id"],
                    "t": firm["tenant"],
                    "c": firm["client"],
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
                    "t": firm["tenant"],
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
                    "t": firm["tenant"],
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
                    "t": firm["tenant"],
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
                    "t": firm["tenant"],
                    "doc": ids["document_id"],
                    "ext": ids["extraction_id"],
                },
            )
            snapshot = {
                "extraction_id": ids["extraction_id"],
                "document_version_id": ids["document_version_id"],
                "validation_run_id": ids["validation_run_id"],
                "ruleset_version": "rules/v1",
                "extraction": _evidenced_extraction(),
                "corrections_applied": [],
                "document": {"id": ids["document_id"], "status": "APPROVED"},
            }
            conn.execute(
                text(
                    "INSERT INTO approvals "
                    "(id, tenant_id, document_id, reviewer_id, decision, comments, "
                    " approved_data, extraction_id, validation_run_id) "
                    "VALUES (:id, :t, :doc, :reviewer, 'APPROVE', 'chaos export', "
                    " CAST(:snapshot AS jsonb), :ext, :run)"
                ),
                {
                    "id": ids["approval_id"],
                    "t": firm["tenant"],
                    "doc": ids["document_id"],
                    "reviewer": firm["user"],
                    "snapshot": json.dumps(snapshot),
                    "ext": ids["extraction_id"],
                    "run": ids["validation_run_id"],
                },
            )
    finally:
        engine.dispose()
    return ids


@pytest.fixture()
def export_firm(seeded_user: dict[str, str], test_database_url: URL) -> Iterator[dict[str, str]]:
    """Seeded owner with the export row tree cleaned up afterwards."""
    yield seeded_user
    tenant = seeded_user["tenant"]
    for sql in (
        "DELETE FROM exports WHERE tenant_id = :t",
        "DELETE FROM approvals WHERE tenant_id = :t",
        "DELETE FROM validation_runs WHERE tenant_id = :t",
        "DELETE FROM extractions WHERE tenant_id = :t",
        "DELETE FROM audit_events WHERE tenant_id = :t",
        "DELETE FROM idempotency_keys WHERE tenant_id = :t",
    ):
        _owner_execute(test_database_url, sql, {"t": tenant})


def _export_rows(test_database_url: URL, tenant: str, document_id: str) -> list[dict[str, Any]]:
    return _owner_rows(
        test_database_url,
        "SELECT id, status, storage_key, error FROM exports "
        "WHERE tenant_id = :t AND document_id = :d ORDER BY created_at",
        {"t": tenant, "d": document_id},
    )


def _document_status(test_database_url: URL, document_id: str) -> str:
    return str(
        owner_scalar(
            test_database_url,
            "SELECT status FROM documents WHERE id = :id",
            {"id": document_id},
        )
    )


async def test_export_storage_outage_keeps_document_approved_and_retryable(
    chaos_env: tuple[AsyncClient, Any, Any, Any],
    export_firm: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§12.3 'Export service unavailable -> document remains approved, not
    falsely exported'.

    Documented service behavior for a StorageError: exactly one export row
    committed as FAILED (never SUCCEEDED/PENDING orphan), no artifact file,
    document still APPROVED, 502 EXPORT_FAILED, download 409. Same-key
    retry after storage heals reuses the row and succeeds.
    """
    api, _settings, _handler, _ocr = chaos_env
    seeded = _seed_approved(test_database_url, export_firm)
    await enter_firm(api, export_firm)
    url = f"/api/documents/{seeded['document_id']}/exports"
    headers = {"Idempotency-Key": f"chaos-exp-{uuid.uuid4().hex}"}

    async def _failing_put_bytes(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise StorageUnavailableError("chaos storage down")

    monkeypatch.setattr(LocalFileStorage, "put_bytes", _failing_put_bytes)

    failed = await api.post(url, json={"format": "CSV"}, headers=headers)
    assert failed.status_code == 502, failed.text
    error = failed.json()["error"]
    assert error["code"] == "EXPORT_FAILED"
    export_id = error["details"]["export_id"]

    rows = _export_rows(test_database_url, export_firm["tenant"], seeded["document_id"])
    assert len(rows) == 1
    assert str(rows[0]["id"]) == export_id
    assert rows[0]["status"] == "FAILED"
    assert rows[0]["storage_key"] is None
    assert "chaos storage down" in str(rows[0]["error"])
    assert _document_status(test_database_url, seeded["document_id"]) == "APPROVED"
    # No artifact leaked into storage for the failed row.
    exports_dir = tmp_path / "storage" / export_firm["tenant"] / "exports"
    assert not exports_dir.exists() or list(exports_dir.glob("*")) == []

    not_ready = await api.get(f"/api/exports/{export_id}/download")
    assert not_ready.status_code == 409, not_ready.text
    assert not_ready.json()["error"]["code"] == "EXPORT_NOT_READY"

    monkeypatch.undo()
    retried = await api.post(url, json={"format": "CSV"}, headers=headers)
    assert retried.status_code == 200, retried.text
    assert retried.json()["id"] == export_id
    assert retried.json()["status"] == "SUCCEEDED"
    assert _document_status(test_database_url, seeded["document_id"]) == "EXPORTED"
    rows = _export_rows(test_database_url, export_firm["tenant"], seeded["document_id"])
    assert len(rows) == 1
    assert rows[0]["status"] == "SUCCEEDED"


async def test_export_serialize_failure_rolls_back_with_no_export_row(
    chaos_env: tuple[AsyncClient, Any, Any, Any],
    export_firm: dict[str, str],
    test_database_url: URL,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Export serialization explodes before the storage call: the whole
    transaction (PENDING row + idempotency claim) must roll back — zero
    export rows, document still APPROVED, same key then creates cleanly.
    """
    api, _settings, _handler, _ocr = chaos_env
    seeded = _seed_approved(test_database_url, export_firm)
    await enter_firm(api, export_firm)
    url = f"/api/documents/{seeded['document_id']}/exports"
    headers = {"Idempotency-Key": f"chaos-exp-ser-{uuid.uuid4().hex}"}

    def _boom(snapshot: dict[str, Any]) -> bytes:
        raise RuntimeError("chaos serialize boom")

    monkeypatch.setattr("backend.application.use_cases.exports.service.snapshot_to_csv", _boom)

    failed = await api.post(url, json={"format": "CSV"}, headers=headers)
    assert failed.status_code == 500, failed.text
    assert _export_rows(test_database_url, export_firm["tenant"], seeded["document_id"]) == []
    assert _document_status(test_database_url, seeded["document_id"]) == "APPROVED"

    monkeypatch.undo()
    created = await api.post(url, json={"format": "CSV"}, headers=headers)
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "SUCCEEDED"
    assert _document_status(test_database_url, seeded["document_id"]) == "EXPORTED"
    rows = _export_rows(test_database_url, export_firm["tenant"], seeded["document_id"])
    assert len(rows) == 1
    assert rows[0]["status"] == "SUCCEEDED"


# ---------------------------------------------------------------------------
# Case 8: duplicate email response callback
# ---------------------------------------------------------------------------


@pytest.fixture()
def followup_firm(seeded_user: dict[str, str], test_database_url: URL) -> Iterator[dict[str, str]]:
    yield seeded_user
    tenant = seeded_user["tenant"]
    for sql in (
        "DELETE FROM follow_up_events WHERE tenant_id = :t",
        "DELETE FROM follow_ups WHERE tenant_id = :t",
        "DELETE FROM audit_events WHERE tenant_id = :t",
        "DELETE FROM documents WHERE tenant_id = :t",
    ):
        _owner_execute(test_database_url, sql, {"t": tenant})


def _seed_followup_document(test_database_url: URL, firm: dict[str, str]) -> str:
    document_id = str(uuid.uuid4())
    sha256 = hashlib.sha256(f"chaos-followup-{document_id}".encode()).hexdigest()
    _owner_execute(
        test_database_url,
        "INSERT INTO documents "
        "(id, tenant_id, client_id, status, document_type, original_filename, "
        " mime_type, storage_key, sha256, file_size_bytes) "
        "VALUES (:id, :t, :c, 'REVIEW_REQUIRED', 'BANK_STATEMENT', 'statement.pdf', "
        " 'application/pdf', :key, :sha, 1234)",
        {
            "id": document_id,
            "t": firm["tenant"],
            "c": firm["client"],
            "key": f"{firm['tenant']}/documents/{sha256}",
            "sha": sha256,
        },
    )
    return document_id


async def test_duplicate_email_response_closes_followup_exactly_once(
    api_client: AsyncClient,
    followup_firm: dict[str, str],
    test_database_url: URL,
) -> None:
    """§12.3 'Email response arrives twice -> follow-up not closed twice'.

    The same provider response callback (same provider_message_id, same
    document) delivered twice: first closes and stamps closed_at, second is
    a 200 no-op returning the identical closed_at. Exactly one CLOSED and
    one RESPONSE_RECORDED event; no orphan follow-up events.
    """
    await enter_firm(api_client, followup_firm)
    document_id = _seed_followup_document(test_database_url, followup_firm)

    draft = await api_client.post(
        "/api/follow-ups",
        json={
            "client_id": followup_firm["client"],
            "subject": "Please send the March bank statement",
            "body": "Hi, please upload the March bank statement.",
        },
    )
    assert draft.status_code == 201, draft.text
    follow_up_id = draft.json()["id"]
    approved = await api_client.post(f"/api/follow-ups/{follow_up_id}/approve")
    assert approved.status_code == 200, approved.text
    sent = await api_client.post(f"/api/follow-ups/{follow_up_id}/send")
    assert sent.status_code == 200, sent.text
    delivered = await api_client.post(
        f"/api/follow-ups/{follow_up_id}/delivery",
        json={"provider_message_id": "chaos-delivery-1"},
    )
    assert delivered.status_code == 200, delivered.text

    payload = {"provider_message_id": "chaos-response-1", "document_id": document_id}
    first = await api_client.post(f"/api/follow-ups/{follow_up_id}/response", json=payload)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "CLOSED"
    assert first.json()["closed_by_document_id"] == document_id
    assert first.json()["closed_at"] is not None

    duplicate = await api_client.post(f"/api/follow-ups/{follow_up_id}/response", json=payload)
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json()["status"] == "CLOSED"
    assert duplicate.json()["closed_at"] == first.json()["closed_at"]
    assert duplicate.json()["closed_by_document_id"] == document_id

    detail = await api_client.get(f"/api/follow-ups/{follow_up_id}")
    assert detail.status_code == 200, detail.text
    event_types = [event["event_type"] for event in detail.json()["events"]]
    assert event_types.count("RESPONSE_RECORDED") == 1
    assert event_types.count("CLOSED") == 1
    db_event_count = owner_scalar(
        test_database_url,
        "SELECT count(*) FROM follow_up_events WHERE follow_up_id = :id",
        {"id": follow_up_id},
    )
    assert db_event_count == len(event_types)
