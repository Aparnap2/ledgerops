"""Shared fixtures/helpers for the T-6.1 §12.4 security suite.

The API client here mirrors the approvals/extraction integration setups:
local (tmp) storage, a stub-extraction fixture file, eager celery, and the
least-privilege app database role. ``second_firm`` builds a fully separate
tenant (owner user + client) through the owner engine and removes its whole
row tree on teardown, so cross-tenant tests never touch ``seeded_user``.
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
from backend.application.security.passwords import hash_password
from backend.application.services.outbox_relay import relay_once
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine

PDF_MARKER = b"%PDF-1.7\nsecurity-suite\n"


@asynccontextmanager
async def _client(
    test_database_url: URL, tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, Settings, Path]]:
    settings = get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False),
            "database_url_sync": test_database_url.render_as_string(hide_password=False),
            "local_storage_root": str(tmp_path / "storage"),
            "max_document_bytes": 8192,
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
            yield client, settings, tmp_path / "storage"
    finally:
        await dispose_engine()


@pytest.fixture()
async def security_api(
    test_database_url: URL,
    seeded_user: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncClient, Settings, Path]]:
    async with _client(test_database_url, tmp_path) as ctx:
        _api, settings, _root = ctx
        monkeypatch.setattr("apps.worker.processing_tasks.get_settings", lambda: settings)
        monkeypatch.setattr(
            "apps.worker.document_tasks.resolve_sync_app_url",
            lambda: app_engine_url(test_database_url).render_as_string(hide_password=False),
        )
        yield ctx


@pytest.fixture()
def eager_celery() -> Iterator[None]:
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    yield
    celery_app.conf.task_always_eager = previous


@pytest.fixture(autouse=True)
def _dlq_database(test_database_url: URL) -> Iterator[None]:
    configure_dlq(app_engine_url(test_database_url).render_as_string(hide_password=False))
    yield
    configure_dlq(None)


# --- owner-engine helpers (test-database owner role, like other suites) ---


def owner_execute(database_url: URL, sql: str, params: dict[str, Any] | None = None) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(sql), params or {})
    finally:
        engine.dispose()


def owner_rows(database_url: URL, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
    finally:
        engine.dispose()
    return [dict(row) for row in rows]


def owner_value(database_url: URL, sql: str, params: dict[str, Any]) -> Any:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            value = conn.execute(text(sql), params).scalar_one()
    finally:
        engine.dispose()
    return value


def set_membership_role(database_url: URL, *, tenant_id: str, user_id: str, role: str) -> None:
    owner_execute(
        database_url,
        "UPDATE memberships SET role = :role WHERE tenant_id = :t AND user_id = :u",
        {"role": role, "t": tenant_id, "u": user_id},
    )


def _delete_firm_tree(database_url: URL, *, tenant_id: str, user_id: str) -> None:
    """Remove every tenant-scoped row the security tests may have created."""
    engine = create_engine(database_url)
    try:
        with engine.begin() as conn:
            for table in (
                "tasks",
                "approvals",
                "exports",
                "document_corrections",
                "exceptions",
                "validation_runs",
                "extractions",
                "processing_runs",
                "audit_events",
                "document_versions",
                "documents",
                "accounting_periods",
                "clients",
                "idempotency_keys",
                "outbox_events",
                "processed_events",
                "integration_connections",
                "memberships",
            ):
                conn.execute(
                    text(f"DELETE FROM {table} WHERE tenant_id = :t"),  # noqa: S608
                    {"t": tenant_id},
                )
            conn.execute(text("DELETE FROM auth_refresh_tokens WHERE user_id = :u"), {"u": user_id})
            conn.execute(text("DELETE FROM auth_sessions WHERE user_id = :u"), {"u": user_id})
            conn.execute(text("DELETE FROM users WHERE id = :u"), {"u": user_id})
            conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tenant_id})
    finally:
        engine.dispose()


@pytest.fixture()
def second_firm(test_database_url: URL) -> Iterator[dict[str, str]]:
    """A second firm: OWNER login (known password) plus its own client."""
    tenant_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    client_id = str(uuid.uuid4())
    password = "second firm password correct"
    email = f"second-{tenant_id[:8]}@example.com"
    owner_execute(
        test_database_url,
        "INSERT INTO tenants (id, name, slug) VALUES (:id, 'Second Firm', :slug)",
        {"id": tenant_id, "slug": f"second-{tenant_id[:8]}"},
    )
    owner_execute(
        test_database_url,
        "INSERT INTO users (id, email, full_name, password_hash) "
        "VALUES (:id, :email, 'Second Owner', :hash)",
        {"id": user_id, "email": email, "hash": hash_password(password)},
    )
    owner_execute(
        test_database_url,
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'OWNER')",
        {"t": tenant_id, "u": user_id},
    )
    owner_execute(
        test_database_url,
        "INSERT INTO clients (id, tenant_id, legal_name) VALUES (:id, :t, 'Second Client')",
        {"id": client_id, "t": tenant_id},
    )
    info = {
        "tenant": tenant_id,
        "user": user_id,
        "client": client_id,
        "email": email,
        "password": password,
    }
    try:
        yield info
    finally:
        _delete_firm_tree(test_database_url, tenant_id=tenant_id, user_id=user_id)


@pytest.fixture()
def cleanup_seeded_tenant(
    seeded_user: dict[str, str], test_database_url: URL
) -> Iterator[dict[str, str]]:
    """Delete API/seed-created rows (tasks etc.) before ``seeded_user`` teardown.

    ``seeded_user`` only deletes documents/clients/etc.; an unlinked task
    would survive and block its tenant delete (RESTRICT). Tests that create
    tasks/exceptions in the seeded tenant request this fixture.
    """
    yield seeded_user
    _delete_firm_tree(
        test_database_url, tenant_id=seeded_user["tenant"], user_id=seeded_user["user"]
    )


# --- API helpers ---


async def enter_firm(api: AsyncClient, email: str, password: str, tenant_id: str) -> None:
    login = await api.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": tenant_id})
    assert selected.status_code == 200, selected.text


async def enter_seeded(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    await enter_firm(api, seeded_user["email"], seeded_user["password"], seeded_user["tenant"])


async def upload_pdf(
    api: AsyncClient,
    client_id: str,
    *,
    marker: bytes = PDF_MARKER,
    filename: str = "bill.pdf",
) -> dict[str, Any]:
    response = await api.post(
        "/api/documents",
        files={"file": (filename, marker, "application/pdf")},
        data={"client_id": client_id},
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def seed_exception_chain(
    test_database_url: URL,
    *,
    tenant_id: str,
    client_id: str,
    code: str = "SEC-EXC",
    severity: str = "MEDIUM",
    status: str = "OPEN",
    assignee_id: str | None = None,
) -> dict[str, str]:
    """Insert document+version+run+extraction+validation+exception (owner engine)."""
    ids = {
        "id": str(uuid.uuid4()),
        "document_id": str(uuid.uuid4()),
        "document_version_id": str(uuid.uuid4()),
        "run_id": str(uuid.uuid4()),
        "extraction_id": str(uuid.uuid4()),
        "validation_run_id": str(uuid.uuid4()),
    }
    sha256 = hashlib.sha256(f"security-{ids['document_id']}".encode()).hexdigest()
    storage_key = f"{tenant_id}/documents/{sha256}"
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO documents "
                    "(id, tenant_id, client_id, status, document_type, original_filename, "
                    " mime_type, storage_key, sha256, file_size_bytes) "
                    "VALUES (:id, :t, :c, 'REVIEW_REQUIRED', 'PURCHASE_INVOICE', 'bill.pdf', "
                    " 'application/pdf', :key, :sha, 1234)"
                ),
                {
                    "id": ids["document_id"],
                    "t": tenant_id,
                    "c": client_id,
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
                    " 'stub-v1', 'extraction/v1', '{}'::jsonb, '{}'::jsonb, 'SUCCEEDED')"
                ),
                {
                    "id": ids["extraction_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ver": ids["document_version_id"],
                    "run": ids["run_id"],
                },
            )
            conn.execute(
                text(
                    "INSERT INTO validation_runs "
                    "(id, tenant_id, document_id, extraction_id, rule_set_version, result, results) "
                    "VALUES (:id, :t, :doc, :ext, 'rules/v1', 'FAILED', '{}'::jsonb)"
                ),
                {
                    "id": ids["validation_run_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ext": ids["extraction_id"],
                },
            )
            conn.execute(
                text(
                    "INSERT INTO exceptions "
                    "(id, tenant_id, document_id, extraction_id, validation_run_id, code, "
                    " severity, status, field, message, evidence, assignee_id) "
                    "VALUES (:id, :t, :doc, :ext, :run, :code, :severity, :status, "
                    " 'invoice_number', 'seeded finding', '{}'::jsonb, :assignee)"
                ),
                {
                    "id": ids["id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ext": ids["extraction_id"],
                    "run": ids["validation_run_id"],
                    "code": code,
                    "severity": severity,
                    "status": status,
                    "assignee": assignee_id,
                },
            )
    finally:
        engine.dispose()
    return ids


def relay_outbox(test_database_url: URL) -> dict[str, int]:
    from apps.worker import document_tasks  # noqa: F401 - registers routes
    from apps.worker.outbox_tasks import _publish

    return relay_once(
        test_database_url.render_as_string(hide_password=False),
        _publish,
        known_event_types={"document.uploaded"},
    )


def evidenced_extraction(supplier_text: str = "Acme Supplies Pvt Ltd") -> dict[str, Any]:
    return {
        "supplier_name": {
            "value": supplier_text,
            "page": 1,
            "source_text": supplier_text,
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


async def pipeline_document(
    api: AsyncClient,
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    *,
    pdf_bytes: bytes,
    extraction: dict[str, Any],
) -> str:
    """Upload + relay the stub pipeline to a VALIDATING document; return its id."""
    (tmp_path / "fixtures.json").write_text(
        json.dumps(
            {
                hashlib.sha256(pdf_bytes).hexdigest(): {
                    "document_type": "PURCHASE_INVOICE",
                    "confidence": "0.95",
                    "extraction_json": json.dumps(extraction),
                }
            }
        ),
        encoding="utf-8",
    )
    await enter_seeded(api, seeded_user)
    uploaded = await upload_pdf(api, seeded_user["client"], marker=pdf_bytes)
    counts = relay_outbox(test_database_url)
    assert counts["done"] == 1, counts
    status = owner_value(
        test_database_url, "SELECT status FROM documents WHERE id = :id", {"id": uploaded["id"]}
    )
    assert status == "VALIDATING", status
    return str(uploaded["id"])


def latest_extraction_id(test_database_url: URL, tenant_id: str, document_id: str) -> str:
    return str(
        owner_value(
            test_database_url,
            "SELECT id FROM extractions WHERE tenant_id = :t AND document_id = :d "
            "AND processing_status = 'SUCCEEDED' ORDER BY created_at DESC LIMIT 1",
            {"t": tenant_id, "d": document_id},
        )
    )
