"""Immutable correction flow (T-4.2).

Pipeline setup mirrors ``test_extraction_pipeline`` (upload -> eager
outbox relay -> stub extraction -> deterministic validation). The
incomplete fixture is missing ``grand_total``, so the document lands in
REVIEW_REQUIRED with an open VAL-001 exception; correcting the total
must append a correction row (extraction untouched), persist a passing
revalidation run, auto-resolve VAL-001, and leave the document in
REVIEW_REQUIRED. Also covers stale extractions, invalid values, wrong
status, idempotent replay, cross-tenant 404 and approval invalidation
(conditional on the T-4.3 approvals table existing).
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

PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\ncorrections-test-body\nendstream\n"
PDF_SHA256 = hashlib.sha256(PDF_BYTES).hexdigest()

# Incomplete evidenced invoice: grand_total deliberately absent so
# VAL-001 fires and the document parks in REVIEW_REQUIRED.
INCOMPLETE_EVIDENCED: dict[str, Any] = {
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

MONEY_VALUE: dict[str, str] = {"amount": "118.00", "currency": "INR"}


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
async def corrections_env(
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


def _rows(test_database_url: URL, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            return [dict(row) for row in conn.execute(text(sql), params).mappings().all()]
    finally:
        engine.dispose()


def _execute(test_database_url: URL, sql: str, params: dict[str, Any]) -> None:
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(sql), params)
    finally:
        engine.dispose()


async def _seed_review_document(
    api: AsyncClient,
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
) -> dict[str, Any]:
    """Upload the incomplete fixture and relay it into REVIEW_REQUIRED."""
    _write_fixtures(
        tmp_path,
        {
            PDF_SHA256: {
                "document_type": "PURCHASE_INVOICE",
                "confidence": "0.95",
                "extraction_json": json.dumps(INCOMPLETE_EVIDENCED),
            }
        },
    )
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)
    document_id = uploaded["id"]

    assert _relay(test_database_url)["done"] == 1

    documents = _rows(
        test_database_url, "SELECT status FROM documents WHERE id = :id", {"id": document_id}
    )
    assert documents[0]["status"] == "REVIEW_REQUIRED"
    extractions = _rows(
        test_database_url,
        "SELECT id, extracted_data, processing_status FROM extractions "
        "WHERE tenant_id = :t AND document_id = :doc",
        {"t": seeded_user["tenant"], "doc": document_id},
    )
    assert len(extractions) == 1
    assert extractions[0]["processing_status"] == "SUCCEEDED"
    open_exceptions = _rows(
        test_database_url,
        "SELECT code, status FROM exceptions "
        "WHERE tenant_id = :t AND document_id = :doc ORDER BY code",
        {"t": seeded_user["tenant"], "doc": document_id},
    )
    assert open_exceptions == [{"code": "VAL-001", "status": "OPEN"}]
    return {
        "document_id": document_id,
        "extraction_id": str(extractions[0]["id"]),
        "extracted_data": extractions[0]["extracted_data"],
    }


async def _correct(
    api: AsyncClient,
    *,
    document_id: str,
    extraction_id: str,
    field_name: str,
    value: Any,
    idempotency_key: str | None = None,
) -> Any:
    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
    return await api.post(
        f"/api/documents/{document_id}/corrections",
        json={"extraction_id": extraction_id, "field_name": field_name, "value": value},
        headers=headers,
    )


def _corrections(test_database_url: URL, tenant_id: str, document_id: str) -> list[dict[str, Any]]:
    return _rows(
        test_database_url,
        "SELECT id, field_name, before_value, after_value, created_by "
        "FROM document_corrections WHERE tenant_id = :t AND document_id = :doc "
        "ORDER BY created_at, id",
        {"t": tenant_id, "doc": document_id},
    )


async def test_correction_revalidates_and_auto_resolves(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = corrections_env
    seeded = await _seed_review_document(api, seeded_user, test_database_url, tmp_path)

    response = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="grand_total",
        value=MONEY_VALUE,
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["document_id"] == seeded["document_id"]
    assert body["extraction_id"] == seeded["extraction_id"]
    assert body["field_name"] == "grand_total"
    assert body["before_value"] is None
    assert body["after_value"] == MONEY_VALUE
    assert body["created_by"] == seeded_user["user"]

    corrections = _corrections(test_database_url, seeded_user["tenant"], seeded["document_id"])
    assert len(corrections) == 1
    assert str(corrections[0]["id"]) == body["id"]

    # The evidenced extraction row is untouched by the correction.
    extractions = _rows(
        test_database_url,
        "SELECT extracted_data FROM extractions WHERE tenant_id = :t AND document_id = :doc",
        {"t": seeded_user["tenant"], "doc": seeded["document_id"]},
    )
    assert len(extractions) == 1
    assert extractions[0]["extracted_data"] == seeded["extracted_data"]

    # Revalidation persisted a passing run for the original extraction.
    runs = _rows(
        test_database_url,
        "SELECT result, extraction_id FROM validation_runs "
        "WHERE tenant_id = :t AND document_id = :doc ORDER BY created_at",
        {"t": seeded_user["tenant"], "doc": seeded["document_id"]},
    )
    assert [str(run["result"]) for run in runs] == ["FAILED", "PASSED"]
    assert str(runs[1]["extraction_id"]) == seeded["extraction_id"]

    exceptions = _rows(
        test_database_url,
        "SELECT code, status, resolution_note FROM exceptions "
        "WHERE tenant_id = :t AND document_id = :doc",
        {"t": seeded_user["tenant"], "doc": seeded["document_id"]},
    )
    assert exceptions == [
        {
            "code": "VAL-001",
            "status": "RESOLVED",
            "resolution_note": f"Resolved by correction {body['id']}",
        }
    ]

    # REVIEW_REQUIRED has no edge back to VALIDATING: the document stays
    # for a reviewer to approve now that validation passes.
    documents = _rows(
        test_database_url,
        "SELECT status FROM documents WHERE id = :id",
        {"id": seeded["document_id"]},
    )
    assert documents[0]["status"] == "REVIEW_REQUIRED"

    audits = _rows(
        test_database_url,
        "SELECT action FROM audit_events WHERE tenant_id = :t AND resource_id = :doc "
        "AND action = 'document.corrected'",
        {"t": seeded_user["tenant"], "doc": seeded["document_id"]},
    )
    assert len(audits) == 1


async def test_stale_extraction_id_is_409(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = corrections_env
    seeded = await _seed_review_document(api, seeded_user, test_database_url, tmp_path)

    response = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=str(uuid.uuid4()),
        field_name="grand_total",
        value=MONEY_VALUE,
    )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "STALE_EXTRACTION"
    assert _corrections(test_database_url, seeded_user["tenant"], seeded["document_id"]) == []


async def test_invalid_value_is_422_and_writes_no_row(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = corrections_env
    seeded = await _seed_review_document(api, seeded_user, test_database_url, tmp_path)

    response = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="grand_total",
        value={"amount": 118.0, "currency": "INR"},
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert _corrections(test_database_url, seeded_user["tenant"], seeded["document_id"]) == []


async def test_correction_on_received_document_is_409(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings = corrections_env
    await _enter_firm(api, seeded_user)
    uploaded = await _upload(api, seeded_user)
    assert uploaded["status"] == "RECEIVED"

    response = await _correct(
        api,
        document_id=uploaded["id"],
        extraction_id=str(uuid.uuid4()),
        field_name="grand_total",
        value=MONEY_VALUE,
    )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "CORRECTION_NOT_ALLOWED"
    assert _corrections(test_database_url, seeded_user["tenant"], uploaded["id"]) == []


async def test_idempotent_replay_returns_same_correction(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = corrections_env
    seeded = await _seed_review_document(api, seeded_user, test_database_url, tmp_path)

    first = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="grand_total",
        value=MONEY_VALUE,
        idempotency_key="correction-key-1",
    )
    assert first.status_code == 201, first.text
    second = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="grand_total",
        value=MONEY_VALUE,
        idempotency_key="correction-key-1",
    )

    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]
    corrections = _corrections(test_database_url, seeded_user["tenant"], seeded["document_id"])
    assert len(corrections) == 1


async def test_cross_tenant_document_is_404(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings = corrections_env
    document_id = str(uuid.uuid4())
    sha256 = hashlib.sha256(f"corrections-cross-tenant-{document_id}".encode()).hexdigest()
    _execute(
        test_database_url,
        "INSERT INTO documents "
        "(id, tenant_id, client_id, status, document_type, original_filename, "
        " mime_type, storage_key, sha256, file_size_bytes) "
        "VALUES (:id, :t, :c, 'REVIEW_REQUIRED', 'PURCHASE_INVOICE', 'bill.pdf', "
        " 'application/pdf', :key, :sha, 1234)",
        {
            "id": document_id,
            "t": seeded_tenants["tenant_b"],
            "c": seeded_tenants["client_b"],
            "key": f"{seeded_tenants['tenant_b']}/documents/{sha256}",
            "sha": sha256,
        },
    )
    await _enter_firm(api, seeded_user)

    response = await _correct(
        api,
        document_id=document_id,
        extraction_id=str(uuid.uuid4()),
        field_name="grand_total",
        value=MONEY_VALUE,
    )

    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_correction_on_approved_document_returns_to_review(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = corrections_env
    seeded = await _seed_review_document(api, seeded_user, test_database_url, tmp_path)

    first = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="grand_total",
        value=MONEY_VALUE,
    )
    assert first.status_code == 201, first.text

    # If the T-4.3 approvals table already exists, seed an active APPROVE
    # row (best effort: its full column set is owned by that task) and
    # assert the correction supersedes it; otherwise the status edge is
    # the assertion.
    approvals = _rows(
        test_database_url,
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name = 'approvals'",
        {},
    )
    approval_id: str | None = None
    if approvals:
        try:
            engine = create_engine(test_database_url)
            try:
                with engine.begin() as conn:
                    approval_id = str(
                        conn.execute(
                            text(
                                "INSERT INTO approvals "
                                "(tenant_id, document_id, reviewer_id, decision) "
                                "VALUES (:t, :doc, :reviewer, 'APPROVE') RETURNING id"
                            ),
                            {
                                "t": seeded_user["tenant"],
                                "doc": seeded["document_id"],
                                "reviewer": seeded_user["user"],
                            },
                        ).scalar_one()
                    )
            finally:
                engine.dispose()
        except Exception:
            approval_id = None

    _execute(
        test_database_url,
        "UPDATE documents SET status = 'APPROVED' WHERE id = :id",
        {"id": seeded["document_id"]},
    )

    second = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="supplier_name",
        value="Acme Corrected Pvt Ltd",
    )

    assert second.status_code == 201, second.text
    assert second.json()["before_value"] == "Acme Supplies Pvt Ltd"
    assert second.json()["after_value"] == "Acme Corrected Pvt Ltd"
    documents = _rows(
        test_database_url,
        "SELECT status FROM documents WHERE id = :id",
        {"id": seeded["document_id"]},
    )
    assert documents[0]["status"] == "REVIEW_REQUIRED"

    if approval_id is not None:
        rows = _rows(
            test_database_url,
            "SELECT superseded_at FROM approvals WHERE id = :id",
            {"id": approval_id},
        )
        assert rows[0]["superseded_at"] is not None


async def test_correction_rolls_back_when_auto_resolve_fails(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.application.use_cases.corrections import service as corrections_service

    api, _settings = corrections_env
    seeded = await _seed_review_document(api, seeded_user, test_database_url, tmp_path)
    corrections_before = _corrections(
        test_database_url, seeded_user["tenant"], seeded["document_id"]
    )
    runs_before = _rows(
        test_database_url,
        "SELECT count(*) AS n FROM validation_runs WHERE document_id = :doc",
        {"doc": seeded["document_id"]},
    )[0]["n"]

    real_transition = corrections_service.transition_exception
    calls = {"n": 0}

    async def flaky_transition(*args: object, **kwargs: object) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("auto-resolve exploded")
        return await real_transition(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(corrections_service, "transition_exception", flaky_transition)

    response = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="grand_total",
        value={"amount": "118.00", "currency": "INR"},
        idempotency_key="corr-fault-autoresolve",
    )
    assert response.status_code == 500, response.text

    # Everything rolled back: no correction, no new validation run,
    # exception still OPEN, document unchanged.
    assert _corrections(test_database_url, seeded_user["tenant"], seeded["document_id"]) == (
        corrections_before
    )
    assert (
        _rows(
            test_database_url,
            "SELECT count(*) AS n FROM validation_runs WHERE document_id = :doc",
            {"doc": seeded["document_id"]},
        )[0]["n"]
        == runs_before
    )
    exceptions = _rows(
        test_database_url,
        "SELECT status FROM exceptions WHERE document_id = :doc",
        {"doc": seeded["document_id"]},
    )
    assert {row["status"] for row in exceptions} == {"OPEN"}
    documents = _rows(
        test_database_url,
        "SELECT status FROM documents WHERE id = :id",
        {"id": seeded["document_id"]},
    )
    assert documents[0]["status"] == "REVIEW_REQUIRED"

    # Retry with the same idempotency key completes exactly once.
    monkeypatch.setattr(corrections_service, "transition_exception", real_transition)
    retry = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="grand_total",
        value={"amount": "118.00", "currency": "INR"},
        idempotency_key="corr-fault-autoresolve",
    )
    assert retry.status_code == 201, retry.text
    assert (
        len(_corrections(test_database_url, seeded_user["tenant"], seeded["document_id"]))
        == len(corrections_before) + 1
    )


async def test_correction_rolls_back_when_final_transition_fails(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.application.use_cases.corrections import service as corrections_service

    api, _settings = corrections_env
    seeded = await _seed_review_document(api, seeded_user, test_database_url, tmp_path)
    # Start APPROVED so the correction must drive a document transition
    # (APPROVED -> REVIEW_REQUIRED), reaching the patched code path.
    _execute(
        test_database_url,
        "UPDATE documents SET status = 'APPROVED' WHERE id = :id",
        {"id": seeded["document_id"]},
    )

    async def boom(*_args: object, **_kwargs: object) -> Any:
        raise RuntimeError("final transition exploded")

    monkeypatch.setattr(corrections_service, "transition_document", boom)

    response = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="grand_total",
        value={"amount": "118.00", "currency": "INR"},
        idempotency_key="corr-fault-transition",
    )
    assert response.status_code == 500, response.text

    assert _corrections(test_database_url, seeded_user["tenant"], seeded["document_id"]) == []
    exceptions = _rows(
        test_database_url,
        "SELECT status FROM exceptions WHERE document_id = :doc",
        {"doc": seeded["document_id"]},
    )
    assert {row["status"] for row in exceptions} == {"OPEN"}
    documents = _rows(
        test_database_url,
        "SELECT status FROM documents WHERE id = :id",
        {"id": seeded["document_id"]},
    )
    assert documents[0]["status"] == "APPROVED"


async def test_version_semantics_bundle_and_snapshot_pin_effective_data(
    corrections_env: tuple[AsyncClient, Settings],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager: None,
) -> None:
    api, _settings = corrections_env
    seeded = await _seed_review_document(api, seeded_user, test_database_url, tmp_path)

    corrected = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="invoice_number",
        value="INV-CORRECTED-1",
        idempotency_key="corr-version-semantics",
    )
    assert corrected.status_code == 201, corrected.text
    correction_id = corrected.json()["id"]

    bundle = await api.get(f"/api/documents/{seeded['document_id']}/review-bundle")
    assert bundle.status_code == 200, bundle.text
    body = bundle.json()
    # document_versions tracks the uploaded SOURCE FILE only: still v1.
    assert body["version"]["version_number"] == 1
    # Original extraction is retained unchanged...
    assert body["extraction"]["extracted_data"]["invoice_number"]["value"] == "INV-1001"
    # ...and corrections are ledger entries against it.
    assert [c["id"] for c in body["corrections"]] == [correction_id]

    # Approving after fixing the missing grand_total pins the EFFECTIVE data.
    fixed = await _correct(
        api,
        document_id=seeded["document_id"],
        extraction_id=seeded["extraction_id"],
        field_name="grand_total",
        value={"amount": "118.00", "currency": "INR"},
        idempotency_key="corr-version-fix-total",
    )
    assert fixed.status_code == 201, fixed.text

    approval = await api.post(
        f"/api/documents/{seeded['document_id']}/approvals",
        json={
            "decision": "APPROVE",
            "expected_extraction_id": seeded["extraction_id"],
        },
        headers={"Idempotency-Key": "corr-version-approve"},
    )
    assert approval.status_code == 201, approval.text
    snapshot = approval.json()["approved_data"]
    assert snapshot["extraction"]["invoice_number"]["value"] == "INV-CORRECTED-1"
    assert snapshot["extraction"]["grand_total"]["value"]["amount"] == "118.00"
    assert correction_id in snapshot["corrections_applied"]
    assert snapshot["document_version_id"] == body["version"]["id"]
