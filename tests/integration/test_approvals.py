"""Human approval decisions (T-4.3): approve / reject / return.

Documents are produced by the real pipeline (upload + eager outbox
relay of the confident stub fixture, landing in VALIDATING with a
succeeded extraction and a PASSED validation run); each test then
manipulates status/exceptions/membership via the owner engine as its
scenario needs. Migration 0020 (document_corrections, T-4.2) may be
absent when this runs in isolation -- the snapshot then carries an
empty ``corrections_applied`` list, which the happy-path test asserts.
"""

import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from tests.support import app_async_url, app_engine_url

from apps.api.main import create_app
from apps.api.routes.approvals import router as approvals_router
from apps.worker.celery_app import app as celery_app
from apps.worker.dlq import configure_dlq
from backend.application.security.passwords import hash_password
from backend.application.services.outbox_relay import relay_once
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine

pytestmark = pytest.mark.integration

PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\napprovals-pipeline-body\nendstream\n"
PDF_SHA256 = hashlib.sha256(PDF_BYTES).hexdigest()
APPROVALS_PATH = "/api/documents/{document_id}/approvals"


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
    # The approvals router is registered in create_app at integration
    # time; include it here when running against a tree where main.py
    # has not been wired yet so this module is testable standalone.
    if APPROVALS_PATH not in {getattr(route, "path", None) for route in app.routes}:
        app.include_router(approvals_router)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://api.local",
        ) as client:
            yield client, settings
    finally:
        await dispose_engine()


@pytest.fixture()
async def approvals_env(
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


def _owner_value(database_url: URL, sql: str, params: dict[str, Any]) -> Any:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            value = conn.execute(text(sql), params).scalar_one()
    finally:
        engine.dispose()
    return value


async def _enter_firm(api: AsyncClient, email: str, password: str, tenant_id: str) -> None:
    login = await api.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": tenant_id})
    assert selected.status_code == 200, selected.text


def _relay(test_database_url: URL) -> dict[str, int]:
    from apps.worker import document_tasks  # noqa: F401 - registers routes
    from apps.worker.outbox_tasks import _publish

    return relay_once(
        test_database_url.render_as_string(hide_password=False),
        _publish,
        known_event_types={"document.uploaded"},
    )


def _evidenced() -> dict[str, Any]:
    return {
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


async def _pipeline_document(
    api: AsyncClient,
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
) -> str:
    """Upload the confident fixture and relay it to a VALIDATING document."""
    (tmp_path / "fixtures.json").write_text(
        json.dumps(
            {
                PDF_SHA256: {
                    "document_type": "PURCHASE_INVOICE",
                    "confidence": "0.95",
                    "extraction_json": json.dumps(_evidenced()),
                }
            }
        ),
        encoding="utf-8",
    )
    await _enter_firm(api, seeded_user["email"], seeded_user["password"], seeded_user["tenant"])
    uploaded = await api.post(
        "/api/documents",
        files={"file": ("bill.pdf", PDF_BYTES, "application/pdf")},
        data={"client_id": seeded_user["client"]},
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["id"]

    counts = _relay(test_database_url)
    assert counts["done"] == 1
    assert _document_status(test_database_url, document_id) == "VALIDATING"
    return document_id


def _document_status(test_database_url: URL, document_id: str) -> str:
    return str(
        _owner_value(
            test_database_url, "SELECT status FROM documents WHERE id = :id", {"id": document_id}
        )
    )


def _latest_extraction_id(test_database_url: URL, tenant_id: str, document_id: str) -> str:
    return str(
        _owner_value(
            test_database_url,
            "SELECT id FROM extractions WHERE tenant_id = :t AND document_id = :d "
            "AND processing_status = 'SUCCEEDED' ORDER BY created_at DESC LIMIT 1",
            {"t": tenant_id, "d": document_id},
        )
    )


def _latest_validation_run(
    test_database_url: URL, tenant_id: str, document_id: str
) -> dict[str, Any]:
    rows = _owner_rows(
        test_database_url,
        "SELECT id, extraction_id, rule_set_version, result FROM validation_runs "
        "WHERE tenant_id = :t AND document_id = :d ORDER BY created_at DESC LIMIT 1",
        {"t": tenant_id, "d": document_id},
    )
    assert rows, "pipeline must have persisted a validation run"
    return rows[0]


def _approval_rows(test_database_url: URL, document_id: str) -> list[dict[str, Any]]:
    return _owner_rows(
        test_database_url,
        "SELECT id, reviewer_id, decision, comments, approved_data, extraction_id, "
        "validation_run_id, superseded_at FROM approvals WHERE document_id = :d "
        "ORDER BY created_at, id",
        {"d": document_id},
    )


def _audit_after(test_database_url: URL, document_id: str, action: str) -> dict[str, Any] | None:
    rows = _owner_rows(
        test_database_url,
        "SELECT after_data FROM audit_events WHERE resource_id = :id AND action = :action "
        "ORDER BY created_at DESC LIMIT 1",
        {"id": document_id, "action": action},
    )
    return rows[0]["after_data"] if rows else None


async def _decide(
    api: AsyncClient,
    document_id: str,
    *,
    decision: str,
    expected_extraction_id: str,
    comments: str | None = None,
    idempotency_key: str | None = None,
) -> Response:
    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
    return await api.post(
        f"/api/documents/{document_id}/approvals",
        json={
            "decision": decision,
            "comments": comments,
            "expected_extraction_id": expected_extraction_id,
        },
        headers=headers,
    )


async def test_approve_happy_path_snapshots_and_audits(
    approvals_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = approvals_env
    document_id = await _pipeline_document(api, seeded_user, test_database_url, tmp_path)
    extraction_id = _latest_extraction_id(test_database_url, seeded_user["tenant"], document_id)
    validation_run = _latest_validation_run(test_database_url, seeded_user["tenant"], document_id)

    response = await _decide(
        api, document_id, decision="APPROVE", expected_extraction_id=extraction_id
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["document_id"] == document_id
    assert body["reviewer_id"] == seeded_user["user"]
    assert body["extraction_id"] == extraction_id
    assert body["validation_run_id"] == str(validation_run["id"])
    snapshot = body["approved_data"]
    assert snapshot["extraction_id"] == extraction_id
    assert snapshot["validation_run_id"] == str(validation_run["id"])
    assert snapshot["ruleset_version"] == validation_run["rule_set_version"]
    assert snapshot["document_version_id"]
    assert snapshot["extraction"]["grand_total"]["value"]["amount"] == "118.00"
    assert snapshot["extraction"]["grand_total"]["value"]["currency"] == "INR"
    assert snapshot["corrections_applied"] == []
    assert snapshot["document"] == {
        "id": document_id,
        "client_id": seeded_user["client"],
        "status_before": "VALIDATING",
    }

    assert _document_status(test_database_url, document_id) == "APPROVED"
    rows = _approval_rows(test_database_url, document_id)
    assert len(rows) == 1
    assert rows[0]["decision"] == "APPROVE"
    assert rows[0]["reviewer_id"] == uuid.UUID(seeded_user["user"])
    assert rows[0]["approved_data"]["extraction_id"] == extraction_id
    assert rows[0]["extraction_id"] == uuid.UUID(extraction_id)

    approve_audit = _audit_after(test_database_url, document_id, "document.approve")
    assert approve_audit is not None
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str)
    assert approve_audit["snapshot_hash"] == hashlib.sha256(canonical.encode()).hexdigest()
    assert approve_audit["approval_id"] == body["id"]
    assert approve_audit["decision"] == "APPROVE"
    assert approve_audit["extraction_id"] == extraction_id
    assert _audit_after(test_database_url, document_id, "document.status_changed") == {
        "status": "APPROVED"
    }


async def test_bookkeeper_cannot_decide(
    approvals_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = approvals_env
    document_id = await _pipeline_document(api, seeded_user, test_database_url, tmp_path)
    extraction_id = _latest_extraction_id(test_database_url, seeded_user["tenant"], document_id)

    _owner_execute(
        test_database_url,
        "UPDATE memberships SET role = 'BOOKKEEPER' WHERE tenant_id = :t AND user_id = :u",
        {"t": seeded_user["tenant"], "u": seeded_user["user"]},
    )
    await _enter_firm(api, seeded_user["email"], seeded_user["password"], seeded_user["tenant"])

    response = await _decide(
        api, document_id, decision="APPROVE", expected_extraction_id=extraction_id
    )

    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"
    assert _document_status(test_database_url, document_id) == "VALIDATING"
    assert _approval_rows(test_database_url, document_id) == []


async def test_stale_expected_extraction_is_409(
    approvals_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = approvals_env
    document_id = await _pipeline_document(api, seeded_user, test_database_url, tmp_path)

    response = await _decide(
        api, document_id, decision="APPROVE", expected_extraction_id=str(uuid.uuid4())
    )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "STALE_VERSION"
    assert _document_status(test_database_url, document_id) == "VALIDATING"
    assert _approval_rows(test_database_url, document_id) == []


async def test_approve_blocked_by_open_high_exception(
    approvals_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = approvals_env
    document_id = await _pipeline_document(api, seeded_user, test_database_url, tmp_path)
    extraction_id = _latest_extraction_id(test_database_url, seeded_user["tenant"], document_id)
    validation_run = _latest_validation_run(test_database_url, seeded_user["tenant"], document_id)
    _owner_execute(
        test_database_url,
        "INSERT INTO exceptions "
        "(tenant_id, document_id, extraction_id, validation_run_id, code, severity, status, "
        " message) "
        "VALUES (:t, :doc, :ext, :run, 'VAL-BLOCK-HIGH', 'HIGH', 'OPEN', 'Blocking finding')",
        {
            "t": seeded_user["tenant"],
            "doc": document_id,
            "ext": extraction_id,
            "run": str(validation_run["id"]),
        },
    )

    response = await _decide(
        api, document_id, decision="APPROVE", expected_extraction_id=extraction_id
    )

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "APPROVAL_BLOCKED"
    assert error["details"]["codes"] == ["VAL-BLOCK-HIGH"]
    assert _document_status(test_database_url, document_id) == "VALIDATING"
    assert _approval_rows(test_database_url, document_id) == []


async def test_reject_requires_comments_then_rejects(
    approvals_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = approvals_env
    document_id = await _pipeline_document(api, seeded_user, test_database_url, tmp_path)
    extraction_id = _latest_extraction_id(test_database_url, seeded_user["tenant"], document_id)
    _owner_execute(
        test_database_url,
        "UPDATE documents SET status = 'REVIEW_REQUIRED' WHERE id = :id",
        {"id": document_id},
    )

    refused = await _decide(
        api, document_id, decision="REJECT", expected_extraction_id=extraction_id
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _document_status(test_database_url, document_id) == "REVIEW_REQUIRED"
    assert _approval_rows(test_database_url, document_id) == []

    response = await _decide(
        api,
        document_id,
        decision="REJECT",
        expected_extraction_id=extraction_id,
        comments="Wrong supplier",
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["decision"] == "REJECT"
    assert body["comments"] == "Wrong supplier"
    assert body["approved_data"] is None
    assert _document_status(test_database_url, document_id) == "REJECTED"
    rows = _approval_rows(test_database_url, document_id)
    assert len(rows) == 1
    assert rows[0]["decision"] == "REJECT"
    assert rows[0]["approved_data"] is None
    reject_audit = _audit_after(test_database_url, document_id, "document.reject")
    assert reject_audit is not None
    assert reject_audit["decision"] == "REJECT"
    assert "snapshot_hash" not in reject_audit


async def test_return_from_approved_goes_to_review_required(
    approvals_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = approvals_env
    document_id = await _pipeline_document(api, seeded_user, test_database_url, tmp_path)
    extraction_id = _latest_extraction_id(test_database_url, seeded_user["tenant"], document_id)

    approved = await _decide(
        api, document_id, decision="APPROVE", expected_extraction_id=extraction_id
    )
    assert approved.status_code == 201, approved.text
    assert _document_status(test_database_url, document_id) == "APPROVED"

    response = await _decide(
        api,
        document_id,
        decision="RETURN",
        expected_extraction_id=extraction_id,
        comments="Needs correction",
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["decision"] == "RETURN"
    assert body["approved_data"] is None
    assert _document_status(test_database_url, document_id) == "REVIEW_REQUIRED"
    rows = _approval_rows(test_database_url, document_id)
    assert [row["decision"] for row in rows] == ["APPROVE", "RETURN"]
    return_audit = _audit_after(test_database_url, document_id, "document.return")
    assert return_audit is not None
    assert return_audit["decision"] == "RETURN"


async def test_idempotent_replay_returns_same_approval(
    approvals_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = approvals_env
    document_id = await _pipeline_document(api, seeded_user, test_database_url, tmp_path)
    extraction_id = _latest_extraction_id(test_database_url, seeded_user["tenant"], document_id)

    first = await _decide(
        api,
        document_id,
        decision="APPROVE",
        expected_extraction_id=extraction_id,
        idempotency_key="approval-replay-key-1",
    )
    assert first.status_code == 201, first.text
    second = await _decide(
        api,
        document_id,
        decision="APPROVE",
        expected_extraction_id=extraction_id,
        idempotency_key="approval-replay-key-1",
    )
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]
    assert _document_status(test_database_url, document_id) == "APPROVED"
    assert len(_approval_rows(test_database_url, document_id)) == 1


async def test_cross_tenant_document_is_404(
    approvals_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = approvals_env
    document_id = await _pipeline_document(api, seeded_user, test_database_url, tmp_path)

    other_tenant = str(uuid.uuid4())
    other_user = str(uuid.uuid4())
    other_password = "other firm password correct"
    _owner_execute(
        test_database_url,
        "INSERT INTO tenants (id, name, slug) VALUES (:id, 'Other Firm', :slug)",
        {"id": other_tenant, "slug": f"other-{other_tenant[:8]}"},
    )
    _owner_execute(
        test_database_url,
        "INSERT INTO users (id, email, full_name, password_hash) "
        "VALUES (:id, :email, 'Other Owner', :hash)",
        {
            "id": other_user,
            "email": f"other-{other_tenant[:8]}@example.com",
            "hash": hash_password(other_password),
        },
    )
    _owner_execute(
        test_database_url,
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'OWNER')",
        {"t": other_tenant, "u": other_user},
    )
    try:
        await _enter_firm(
            api, f"other-{other_tenant[:8]}@example.com", other_password, other_tenant
        )
        response = await _decide(
            api, document_id, decision="APPROVE", expected_extraction_id=str(uuid.uuid4())
        )
        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "NOT_FOUND"
        assert _document_status(test_database_url, document_id) == "VALIDATING"
        assert _approval_rows(test_database_url, document_id) == []
    finally:
        _owner_execute(
            test_database_url, "DELETE FROM memberships WHERE tenant_id = :t", {"t": other_tenant}
        )
        _owner_execute(test_database_url, "DELETE FROM users WHERE id = :u", {"u": other_user})
        _owner_execute(test_database_url, "DELETE FROM tenants WHERE id = :t", {"t": other_tenant})
