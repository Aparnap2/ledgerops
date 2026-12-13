"""Dashboard summary API (T-5.1): tenant aggregates reconcile exactly.

Fixtures are seeded through the owner engine (documents, exception
chains, tasks, processing runs) and the checklists API (templates,
instances, item patches) so every dashboard number can be reconciled
against known rows. A second tenant is seeded with skewing rows and
removed in a ``finally`` block; it must be invisible to the first
tenant's summary. The EXPLAIN test proves the by-status aggregation
can use ``idx_documents_status_received`` (tenant_id, status,
received_at) — the (tenant_id, status) index — with seqscan disabled
on a dedicated connection.
"""

import hashlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from backend.application.security.passwords import hash_password
from backend.domain.documents.models import DOCUMENT_STATUSES

pytestmark = pytest.mark.integration

PAST = datetime(2020, 1, 1, tzinfo=UTC)
FUTURE = datetime(2999, 1, 1, tzinfo=UTC)
BASE = datetime(2026, 1, 1, tzinfo=UTC)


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


def _delete_tenant_rows(database_url: URL, tenant_id: str) -> None:
    for sql in (
        "DELETE FROM checklist_evidence WHERE tenant_id = :t",
        "DELETE FROM checklist_items WHERE tenant_id = :t",
        "DELETE FROM client_checklists WHERE tenant_id = :t",
        "DELETE FROM checklist_template_items WHERE tenant_id = :t",
        "DELETE FROM checklist_templates WHERE tenant_id = :t",
        "DELETE FROM tasks WHERE tenant_id = :t",
        "DELETE FROM exceptions WHERE tenant_id = :t",
        "DELETE FROM validation_runs WHERE tenant_id = :t",
        "DELETE FROM extractions WHERE tenant_id = :t",
        "DELETE FROM processing_runs WHERE tenant_id = :t",
        "DELETE FROM document_versions WHERE tenant_id = :t",
        "DELETE FROM documents WHERE tenant_id = :t",
        "DELETE FROM audit_events WHERE tenant_id = :t",
    ):
        _owner_execute(database_url, sql, {"t": tenant_id})


@pytest.fixture()
def firm(seeded_user: dict[str, str], test_database_url: URL) -> Iterator[dict[str, Any]]:
    """Seeded owner plus BOOKKEEPER / CLIENT_USER / AUDITOR members."""
    extras: dict[str, dict[str, Any]] = {}
    for label, role in (
        ("bookkeeper", "BOOKKEEPER"),
        ("client_user", "CLIENT_USER"),
        ("auditor", "AUDITOR"),
    ):
        user_id = str(uuid.uuid4())
        email = f"{label}-{uuid.uuid4().hex[:8]}@example.com"
        password = f"{label} password correct"
        _owner_execute(
            test_database_url,
            "INSERT INTO users (id, email, full_name, password_hash) "
            "VALUES (:id, :email, :name, :hash)",
            {"id": user_id, "email": email, "name": label.title(), "hash": hash_password(password)},
        )
        _owner_execute(
            test_database_url,
            "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, :role)",
            {"t": seeded_user["tenant"], "u": user_id, "role": role},
        )
        extras[label] = {"id": user_id, "email": email, "password": password, "role": role}
    info: dict[str, Any] = {**seeded_user, **extras}
    yield info
    tenant = seeded_user["tenant"]
    _delete_tenant_rows(test_database_url, tenant)
    for extra in extras.values():
        _owner_execute(
            test_database_url, "DELETE FROM memberships WHERE user_id = :u", {"u": extra["id"]}
        )
        _owner_execute(test_database_url, "DELETE FROM users WHERE id = :u", {"u": extra["id"]})


def _seed_document(test_database_url: URL, *, tenant_id: str, client_id: str, status: str) -> str:
    document_id = str(uuid.uuid4())
    sha256 = hashlib.sha256(f"dashboard-{document_id}".encode()).hexdigest()
    _owner_execute(
        test_database_url,
        "INSERT INTO documents "
        "(id, tenant_id, client_id, status, document_type, original_filename, "
        " mime_type, storage_key, sha256, file_size_bytes) "
        "VALUES (:id, :t, :c, :status, 'PURCHASE_INVOICE', 'bill.pdf', "
        " 'application/pdf', :key, :sha, 1234)",
        {
            "id": document_id,
            "t": tenant_id,
            "c": client_id,
            "status": status,
            "key": f"{tenant_id}/documents/{sha256}",
            "sha": sha256,
        },
    )
    return document_id


def _seed_version(
    test_database_url: URL, *, tenant_id: str, document_id: str, version_number: int = 1
) -> str:
    version_id = str(uuid.uuid4())
    sha256 = hashlib.sha256(
        f"dashboard-version-{document_id}-{version_number}".encode()
    ).hexdigest()
    _owner_execute(
        test_database_url,
        "INSERT INTO document_versions "
        "(id, tenant_id, document_id, version_number, storage_key, sha256) "
        "VALUES (:id, :t, :doc, :num, :key, :sha)",
        {
            "id": version_id,
            "t": tenant_id,
            "doc": document_id,
            "num": version_number,
            "key": f"{tenant_id}/documents/{sha256}",
            "sha": sha256,
        },
    )
    return version_id


def _seed_run(
    test_database_url: URL,
    *,
    tenant_id: str,
    document_id: str,
    version_id: str,
    status: str,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> str:
    run_id = str(uuid.uuid4())
    _owner_execute(
        test_database_url,
        "INSERT INTO processing_runs "
        "(id, tenant_id, document_id, document_version_id, status, started_at, finished_at) "
        "VALUES (:id, :t, :doc, :ver, :status, :started, :finished)",
        {
            "id": run_id,
            "t": tenant_id,
            "doc": document_id,
            "ver": version_id,
            "status": status,
            "started": started_at,
            "finished": finished_at,
        },
    )
    return run_id


def _seed_exceptions(
    test_database_url: URL,
    *,
    tenant_id: str,
    document_id: str,
    items: list[tuple[str, str, str]],
) -> None:
    """Insert exceptions sharing one document/version/run/extraction chain."""
    version_id = _seed_version(test_database_url, tenant_id=tenant_id, document_id=document_id)
    run_id = _seed_run(
        test_database_url,
        tenant_id=tenant_id,
        document_id=document_id,
        version_id=version_id,
        status="SUCCEEDED",
    )
    extraction_id = str(uuid.uuid4())
    validation_run_id = str(uuid.uuid4())
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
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
                    "id": extraction_id,
                    "t": tenant_id,
                    "doc": document_id,
                    "ver": version_id,
                    "run": run_id,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO validation_runs "
                    "(id, tenant_id, document_id, extraction_id, rule_set_version, result, results) "
                    "VALUES (:id, :t, :doc, :ext, 'rules/v1', 'FAILED', '{}'::jsonb)"
                ),
                {
                    "id": validation_run_id,
                    "t": tenant_id,
                    "doc": document_id,
                    "ext": extraction_id,
                },
            )
            for code, severity, status in items:
                conn.execute(
                    text(
                        "INSERT INTO exceptions "
                        "(id, tenant_id, document_id, extraction_id, validation_run_id, code, "
                        " severity, status, field, message, evidence) "
                        "VALUES (:id, :t, :doc, :ext, :run, :code, :severity, :status, "
                        " 'invoice_number', 'seeded finding', '{}'::jsonb)"
                    ),
                    {
                        "id": str(uuid.uuid4()),
                        "t": tenant_id,
                        "doc": document_id,
                        "ext": extraction_id,
                        "run": validation_run_id,
                        "code": code,
                        "severity": severity,
                        "status": status,
                    },
                )
    finally:
        engine.dispose()


def _seed_task(
    test_database_url: URL,
    *,
    tenant_id: str,
    status: str,
    due_at: datetime | None,
    title: str,
) -> str:
    task_id = str(uuid.uuid4())
    _owner_execute(
        test_database_url,
        "INSERT INTO tasks (id, tenant_id, title, status, due_at) "
        "VALUES (:id, :t, :title, :status, :due)",
        {"id": task_id, "t": tenant_id, "title": title, "status": status, "due": due_at},
    )
    return task_id


def _seed_client(test_database_url: URL, *, tenant_id: str, name: str) -> str:
    client_id = str(uuid.uuid4())
    _owner_execute(
        test_database_url,
        "INSERT INTO clients (id, tenant_id, legal_name) VALUES (:id, :t, :name)",
        {"id": client_id, "t": tenant_id, "name": name},
    )
    return client_id


async def _login(api: AsyncClient, email: str, password: str, tenant_id: str) -> None:
    login = await api.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": tenant_id})
    assert selected.status_code == 200, selected.text


async def _as_owner(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(api, firm["email"], firm["password"], firm["tenant"])


async def _create_template(
    api: AsyncClient, *, name: str, items: list[dict[str, Any]]
) -> dict[str, Any]:
    response = await api.post("/api/checklists/templates", json={"name": name, "items": items})
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


async def _instantiate(api: AsyncClient, client_id: str, template_id: str) -> dict[str, Any]:
    response = await api.post(
        f"/api/checklists/clients/{client_id}/instantiate", json={"template_id": template_id}
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def _item_by_name(detail: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in detail["items"] if item["name"] == name)


async def _patch_item(
    api: AsyncClient,
    checklist_id: str,
    item_id: str,
    payload: dict[str, Any],
) -> None:
    response = await api.patch(f"/api/checklists/{checklist_id}/items/{item_id}", json=payload)
    assert response.status_code == 200, response.text


def _seed_other_tenant(test_database_url: URL) -> tuple[str, str]:
    """Skewing rows under a throwaway tenant; returns (tenant_id, client_id)."""
    tenant_id = str(uuid.uuid4())
    client_id = str(uuid.uuid4())
    _owner_execute(
        test_database_url,
        "INSERT INTO tenants (id, name, slug) VALUES (:id, 'Other Firm', :slug)",
        {"id": tenant_id, "slug": f"other-{tenant_id[:8]}"},
    )
    _owner_execute(
        test_database_url,
        "INSERT INTO clients (id, tenant_id, legal_name) VALUES (:id, :t, 'Other Client')",
        {"id": client_id, "t": tenant_id},
    )
    other_docs = [
        _seed_document(
            test_database_url, tenant_id=tenant_id, client_id=client_id, status="REVIEW_REQUIRED"
        )
        for _ in range(5)
    ]
    for _ in range(5):
        _seed_document(
            test_database_url, tenant_id=tenant_id, client_id=client_id, status="RECEIVED"
        )
    _seed_exceptions(
        test_database_url,
        tenant_id=tenant_id,
        document_id=other_docs[0],
        items=[("OTHER-CRITICAL", "CRITICAL", "OPEN"), ("OTHER-LOW", "LOW", "OPEN")],
    )
    _seed_task(
        test_database_url, tenant_id=tenant_id, status="TODO", due_at=PAST, title="other overdue"
    )
    version_id = _seed_version(test_database_url, tenant_id=tenant_id, document_id=other_docs[1])
    _seed_run(
        test_database_url,
        tenant_id=tenant_id,
        document_id=other_docs[1],
        version_id=version_id,
        status="SUCCEEDED",
        started_at=BASE,
        finished_at=BASE + timedelta(seconds=9999),
    )
    # One mandatory ACCEPTED checklist item for the other client.
    template_id = str(uuid.uuid4())
    template_item_id = str(uuid.uuid4())
    checklist_id = str(uuid.uuid4())
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO checklist_templates (id, tenant_id, name) VALUES (:id, :t, 'Other')"
                ),
                {"id": template_id, "t": tenant_id},
            )
            conn.execute(
                text(
                    "INSERT INTO checklist_template_items "
                    "(id, tenant_id, template_id, name, required, sequence) "
                    "VALUES (:id, :t, :tpl, 'Other item', true, 0)"
                ),
                {"id": template_item_id, "t": tenant_id, "tpl": template_id},
            )
            conn.execute(
                text(
                    "INSERT INTO client_checklists (id, tenant_id, client_id, template_id) "
                    "VALUES (:id, :t, :c, :tpl)"
                ),
                {"id": checklist_id, "t": tenant_id, "c": client_id, "tpl": template_id},
            )
            conn.execute(
                text(
                    "INSERT INTO checklist_items "
                    "(id, tenant_id, checklist_id, template_item_id, status) "
                    "VALUES (:id, :t, :chk, :item, 'ACCEPTED')"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "t": tenant_id,
                    "chk": checklist_id,
                    "item": template_item_id,
                },
            )
    finally:
        engine.dispose()
    return tenant_id, client_id


def _delete_other_tenant(test_database_url: URL, tenant_id: str, client_id: str) -> None:
    _delete_tenant_rows(test_database_url, tenant_id)
    _owner_execute(test_database_url, "DELETE FROM clients WHERE id = :c", {"c": client_id})
    _owner_execute(test_database_url, "DELETE FROM tenants WHERE id = :t", {"t": tenant_id})


async def test_dashboard_summary_reconciles_exactly(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    tenant = firm["tenant"]
    client_a = firm["client"]

    # Documents: RECEIVED x2, REVIEW_REQUIRED x3, APPROVED x1, FAILED x1.
    received_docs = [
        _seed_document(test_database_url, tenant_id=tenant, client_id=client_a, status="RECEIVED")
        for _ in range(2)
    ]
    review_docs = [
        _seed_document(
            test_database_url,
            tenant_id=tenant,
            client_id=client_a,
            status="REVIEW_REQUIRED",
        )
        for _ in range(3)
    ]
    _seed_document(test_database_url, tenant_id=tenant, client_id=client_a, status="APPROVED")
    _seed_document(test_database_url, tenant_id=tenant, client_id=client_a, status="FAILED")

    # Exceptions on review_docs[0]: open CRITICAL x2, HIGH x2, LOW x1.
    _seed_exceptions(
        test_database_url,
        tenant_id=tenant,
        document_id=review_docs[0],
        items=[
            ("DASH-CRIT-1", "CRITICAL", "OPEN"),
            ("DASH-CRIT-2", "CRITICAL", "IN_PROGRESS"),
            ("DASH-HIGH-1", "HIGH", "WAITING_FOR_CLIENT"),
            ("DASH-HIGH-2", "HIGH", "OPEN"),
            ("DASH-MED-DONE", "MEDIUM", "RESOLVED"),
            ("DASH-LOW-DISMISSED", "LOW", "DISMISSED"),
            ("DASH-LOW-1", "LOW", "OPEN"),
        ],
    )

    # Tasks: TODO/IN_PROGRESS/BLOCKED past due are overdue (3).
    _seed_task(test_database_url, tenant_id=tenant, status="TODO", due_at=PAST, title="t1")
    _seed_task(test_database_url, tenant_id=tenant, status="IN_PROGRESS", due_at=PAST, title="t2")
    _seed_task(test_database_url, tenant_id=tenant, status="BLOCKED", due_at=PAST, title="t3")
    _seed_task(test_database_url, tenant_id=tenant, status="DONE", due_at=PAST, title="t4")
    _seed_task(test_database_url, tenant_id=tenant, status="CANCELLED", due_at=PAST, title="t5")
    _seed_task(test_database_url, tenant_id=tenant, status="TODO", due_at=FUTURE, title="t6")
    _seed_task(test_database_url, tenant_id=tenant, status="TODO", due_at=None, title="t7")

    # Processing: 20 succeeded runs of 1..20s (avg 10.5, p95 rank 19 -> 19.0)
    # plus distractors that must be excluded.
    proc_version = _seed_version(test_database_url, tenant_id=tenant, document_id=received_docs[0])
    for seconds in range(1, 21):
        _seed_run(
            test_database_url,
            tenant_id=tenant,
            document_id=received_docs[0],
            version_id=proc_version,
            status="SUCCEEDED",
            started_at=BASE,
            finished_at=BASE + timedelta(seconds=seconds),
        )
    _seed_run(
        test_database_url,
        tenant_id=tenant,
        document_id=received_docs[0],
        version_id=proc_version,
        status="FAILED",
        started_at=BASE,
        finished_at=BASE + timedelta(seconds=9999),
    )
    _seed_run(
        test_database_url,
        tenant_id=tenant,
        document_id=received_docs[0],
        version_id=proc_version,
        status="SUCCEEDED",
        started_at=BASE,
        finished_at=None,
    )

    other_tenant, other_client = _seed_other_tenant(test_database_url)
    try:
        await _as_owner(api_client, firm)

        client_b = _seed_client(test_database_url, tenant_id=tenant, name="Client B")
        client_c = _seed_client(test_database_url, tenant_id=tenant, name="Client C (none)")

        # Client A, template 1: 4 mandatory + 1 optional.
        template1 = await _create_template(
            api_client,
            name="Dash monthly",
            items=[
                {"name": "Bank", "document_types": ["BANK_STATEMENT"], "required": True},
                {"name": "Invoice", "document_types": ["PURCHASE_INVOICE"], "required": True},
                {"name": "Tax", "document_types": ["OTHER"], "required": True},
                {"name": "Payroll", "document_types": ["OTHER"], "required": True},
                {"name": "Memo", "document_types": ["OTHER"], "required": False},
            ],
        )
        instance1 = await _instantiate(api_client, client_a, template1["id"])
        await _patch_item(
            api_client,
            instance1["id"],
            _item_by_name(instance1, "Bank")["id"],
            {"status": "RECEIVED"},
        )
        await _patch_item(
            api_client,
            instance1["id"],
            _item_by_name(instance1, "Invoice")["id"],
            {"status": "ACCEPTED"},
        )
        await _patch_item(
            api_client,
            instance1["id"],
            _item_by_name(instance1, "Tax")["id"],
            {"status": "WAIVED", "waive_reason": "nil activity"},
        )
        await _patch_item(
            api_client,
            instance1["id"],
            _item_by_name(instance1, "Payroll")["id"],
            {"status": "REQUESTED"},
        )
        await _patch_item(
            api_client,
            instance1["id"],
            _item_by_name(instance1, "Memo")["id"],
            {"status": "ACCEPTED"},
        )

        # Client A, template 2: 2 mandatory, 1 satisfied (UNDER_REVIEW).
        template2 = await _create_template(
            api_client,
            name="Dash extra",
            items=[
                {"name": "Sales", "document_types": ["OTHER"], "required": True},
                {"name": "Ledger", "document_types": ["OTHER"], "required": True},
            ],
        )
        instance2 = await _instantiate(api_client, client_a, template2["id"])
        await _patch_item(
            api_client,
            instance2["id"],
            _item_by_name(instance2, "Sales")["id"],
            {"status": "UNDER_REVIEW"},
        )

        # Client B: optional-only checklist -> mandatory_total 0, percent null.
        template3 = await _create_template(
            api_client,
            name="Dash optional",
            items=[{"name": "Note", "document_types": ["OTHER"], "required": False}],
        )
        await _instantiate(api_client, client_b, template3["id"])

        response = await api_client.get("/api/dashboard/summary")
        assert response.status_code == 200, response.text
        body = response.json()

        generated_at = datetime.fromisoformat(body["generated_at"])
        assert generated_at.tzinfo is not None
        assert abs((datetime.now(UTC) - generated_at).total_seconds()) < 60

        expected_by_status = dict.fromkeys(DOCUMENT_STATUSES, 0)
        expected_by_status.update({"RECEIVED": 2, "REVIEW_REQUIRED": 3, "APPROVED": 1, "FAILED": 1})
        assert body["documents"] == {"total": 7, "by_status": expected_by_status}
        assert body["awaiting_review"] == 3

        assert body["open_exceptions"] == {
            "total": 5,
            "by_severity": {"CRITICAL": 2, "HIGH": 2, "MEDIUM": 0, "LOW": 1},
        }
        assert body["overdue_tasks"] == 3

        readiness = {row["client_id"]: row for row in body["client_readiness"]}
        assert set(readiness) == {client_a, client_b}
        assert other_client not in readiness
        assert client_c not in readiness
        assert readiness[client_a] == {
            "client_id": client_a,
            "mandatory_total": 6,
            "mandatory_satisfied": 4,
            "percent_satisfied": 0.6667,
        }
        assert readiness[client_b] == {
            "client_id": client_b,
            "mandatory_total": 0,
            "mandatory_satisfied": 0,
            "percent_satisfied": None,
        }

        assert body["processing"] == {
            "runs_succeeded": 20,
            "avg_duration_seconds": 10.5,
            "p95_duration_seconds": 19.0,
        }
    finally:
        _delete_other_tenant(test_database_url, other_tenant, other_client)


async def test_dashboard_summary_empty_tenant(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)

    response = await api_client.get("/api/dashboard/summary")
    assert response.status_code == 200, response.text
    body = response.json()

    assert datetime.fromisoformat(body["generated_at"]).tzinfo is not None
    assert body["documents"] == {
        "total": 0,
        "by_status": dict.fromkeys(DOCUMENT_STATUSES, 0),
    }
    assert body["awaiting_review"] == 0
    assert body["open_exceptions"] == {
        "total": 0,
        "by_severity": {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0},
    }
    assert body["overdue_tasks"] == 0
    assert body["client_readiness"] == []
    assert body["processing"] == {
        "runs_succeeded": 0,
        "avg_duration_seconds": None,
        "p95_duration_seconds": None,
    }


async def test_dashboard_summary_unauthenticated_is_401(api_client: AsyncClient) -> None:
    response = await api_client.get("/api/dashboard/summary")
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"


async def test_dashboard_summary_client_user_and_auditor_are_403(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    for label in ("client_user", "auditor"):
        extra = firm[label]
        await _login(api_client, extra["email"], extra["password"], firm["tenant"])
        response = await api_client.get("/api/dashboard/summary")
        assert response.status_code == 403, (label, response.text)
        assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_dashboard_summary_bookkeeper_is_200(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"], status="RECEIVED"
    )
    extra = firm["bookkeeper"]
    await _login(api_client, extra["email"], extra["password"], firm["tenant"])

    response = await api_client.get("/api/dashboard/summary")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["documents"]["total"] == 1
    assert body["documents"]["by_status"]["RECEIVED"] == 1
    assert body["documents"]["by_status"]["REVIEW_REQUIRED"] == 0


def test_documents_by_status_aggregation_uses_tenant_status_index(
    firm: dict[str, Any], test_database_url: URL
) -> None:
    tenant = firm["tenant"]
    client = firm["client"]

    index_rows = _owner_rows(
        test_database_url,
        "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'documents' "
        "AND indexname = 'idx_documents_status_received'",
        {},
    )
    assert index_rows, "idx_documents_status_received missing"
    assert "(tenant_id, status, received_at)" in index_rows[0]["indexdef"]

    _owner_execute(
        test_database_url,
        "INSERT INTO documents "
        "(id, tenant_id, client_id, status, original_filename, mime_type, storage_key, "
        " sha256, file_size_bytes) "
        "SELECT gen_random_uuid(), :t, :c, 'RECEIVED', 'bulk-' || g || '.pdf', "
        " 'application/pdf', :t_text || '/bulk/' || g, "
        "rpad(md5(g::text || :t_text), 64, '0'), 1234 "
        "FROM generate_series(1, 2000) AS g",
        {"t": tenant, "c": client, "t_text": tenant},
    )

    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL enable_seqscan = off"))
            nested = conn.execute(
                text("SELECT status, count(*) FROM documents WHERE tenant_id = :t GROUP BY status"),
                {"t": tenant},
            ).all()
            assert [(str(status), int(n)) for status, n in nested] == [("RECEIVED", 2000)]
            plan_rows = (
                conn.execute(
                    text(
                        "EXPLAIN SELECT status, count(*) FROM documents "
                        "WHERE tenant_id = :t GROUP BY status"
                    ),
                    {"t": tenant},
                )
                .scalars()
                .all()
            )
    finally:
        engine.dispose()
    plan = "\n".join(str(row) for row in plan_rows)
    assert "Seq Scan on documents" not in plan, plan
    assert "idx_documents_status_received" in plan, plan
