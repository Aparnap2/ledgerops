"""Exception lifecycle + validation runner (T-3.4).

Seeds tenant/client/document/version/run/extraction through the owner
engine (the pipeline pattern), then drives the app-role service layer:
``run_validation`` with a synthetic single-issue rule registry, idempotent
exception creation on rerun, resolve/reopen guards, CRITICAL-dismiss
forbidden, assignment membership, and cross-tenant 404s.
"""

import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

import pytest
from contracts.extraction.models import ValidationIssue
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services.exceptions import (
    assign_exception,
    run_validation,
    transition_exception,
)
from backend.infrastructure.database.session import session_factory, set_tenant_context
from backend.infrastructure.errors import AppError
from backend.validation.engine import ValidationEngine
from backend.validation.registry import RuleRegistry, ValidationContext

pytestmark = pytest.mark.integration

Severity = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]

EVIDENCED: dict[str, Any] = {
    "supplier_name": {"value": "Acme Supplies Pvt Ltd", "page": 1, "confidence": "0.95"},
    "supplier_gstin": {"value": "29ABCDE1234F1Z5", "page": 1},
    "invoice_number": {"value": "INV-1001", "page": 1},
    "invoice_date": {"value": "2026-12-01", "page": 1},
    "grand_total": {"value": {"amount": "118.00", "currency": "INR"}, "page": 1},
    "lines": [],
}


class _IssueRule:
    """Synthetic one-issue rule so tests never depend on the real ruleset."""

    version = 1

    def __init__(self, *, code: str, severity: Severity, field: str | None = None) -> None:
        self.id = f"TEST-{code}"
        self._code = code
        self._severity = severity
        self._field = field

    def evaluate(self, ctx: ValidationContext) -> list[ValidationIssue]:
        _ = ctx
        return [
            ValidationIssue(
                code=self._code,
                severity=self._severity,
                field=self._field,
                message=f"synthetic {self._severity} finding",
                evidence={"synthetic": True},
            )
        ]


def _engine(*, code: str, severity: Severity, field: str | None = None) -> ValidationEngine:
    registry = RuleRegistry()
    registry.register(_IssueRule(code=code, severity=severity, field=field))
    return ValidationEngine(registry)


def _seed_document(test_database_url: URL, *, tenant_id: str, client_id: str) -> dict[str, str]:
    """Insert document+version+run+extraction via the owner engine."""
    ids = {
        "document_id": str(uuid.uuid4()),
        "document_version_id": str(uuid.uuid4()),
        "run_id": str(uuid.uuid4()),
        "extraction_id": str(uuid.uuid4()),
    }
    sha256 = hashlib.sha256(f"exception-lifecycle-{ids['document_id']}".encode()).hexdigest()
    storage_key = f"{tenant_id}/documents/{sha256}"
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO documents "
                    "(id, tenant_id, client_id, status, document_type, original_filename, "
                    " mime_type, storage_key, sha256, file_size_bytes) "
                    "VALUES (:id, :t, :c, 'VALIDATING', 'PURCHASE_INVOICE', 'bill.pdf', "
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
                    " 'stub-v1', 'extraction/v1', CAST(:data AS jsonb), '{}'::jsonb, "
                    " 'SUCCEEDED')"
                ),
                {
                    "id": ids["extraction_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ver": ids["document_version_id"],
                    "run": ids["run_id"],
                    "data": json.dumps(EVIDENCED),
                },
            )
    finally:
        engine.dispose()
    return ids


@asynccontextmanager
async def _tenant_session(tenant_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    async with session_factory()() as session:
        await set_tenant_context(session, tenant_id)
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise


def _owner_rows(test_database_url: URL, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    engine = create_engine(test_database_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
    finally:
        engine.dispose()
    return [dict(row) for row in rows]


def _exceptions(test_database_url: URL, tenant_id: str, document_id: str) -> list[dict[str, Any]]:
    return _owner_rows(
        test_database_url,
        "SELECT id, code, severity, status, field, message, assignee_id, resolution_note "
        "FROM exceptions WHERE tenant_id = :t AND document_id = :doc ORDER BY created_at, code",
        {"t": tenant_id, "doc": document_id},
    )


def _document_status(test_database_url: URL, document_id: str) -> str:
    rows = _owner_rows(
        test_database_url, "SELECT status FROM documents WHERE id = :id", {"id": document_id}
    )
    return str(rows[0]["status"])


def _audit_actions(test_database_url: URL, resource_id: str) -> list[str]:
    rows = _owner_rows(
        test_database_url,
        "SELECT action FROM audit_events WHERE resource_id = :id ORDER BY created_at",
        {"id": resource_id},
    )
    return [str(row["action"]) for row in rows]


async def _run(
    *,
    tenant_id: str,
    ids: dict[str, str],
    engine: ValidationEngine,
) -> Any:
    async with _tenant_session(uuid.UUID(tenant_id)) as session:
        return await run_validation(
            session,
            tenant_id=uuid.UUID(tenant_id),
            document_id=uuid.UUID(ids["document_id"]),
            extraction_id=uuid.UUID(ids["extraction_id"]),
            engine=engine,
        )


async def _transition(
    *,
    tenant_id: str,
    actor_id: str,
    exception_id: str,
    target: str,
    note: str | None = None,
) -> dict[str, Any]:
    async with _tenant_session(uuid.UUID(tenant_id)) as session:
        return await transition_exception(
            session,
            tenant_id=uuid.UUID(tenant_id),
            actor_id=uuid.UUID(actor_id),
            exception_id=uuid.UUID(exception_id),
            target=target,
            note=note,
        )


async def _run_and_seed_low(
    test_database_url: URL, seeded_tenants: dict[str, str]
) -> tuple[dict[str, str], dict[str, Any]]:
    ids = _seed_document(
        test_database_url,
        tenant_id=seeded_tenants["tenant_a"],
        client_id=seeded_tenants["client_a"],
    )
    await _run(
        tenant_id=seeded_tenants["tenant_a"],
        ids=ids,
        engine=_engine(code="TEST_LOW_MISSING", severity="LOW", field="invoice_number"),
    )
    rows = _exceptions(test_database_url, seeded_tenants["tenant_a"], ids["document_id"])
    assert len(rows) == 1
    return ids, rows[0]


async def test_run_validation_creates_exception_run_and_review_required(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    _ = app_settings
    ids, exception = await _run_and_seed_low(test_database_url, seeded_tenants)

    assert exception["code"] == "TEST_LOW_MISSING"
    assert exception["severity"] == "LOW"
    assert exception["status"] == "OPEN"
    assert exception["field"] == "invoice_number"
    assert _document_status(test_database_url, ids["document_id"]) == "REVIEW_REQUIRED"

    runs = _owner_rows(
        test_database_url,
        "SELECT result, rule_set_version, results FROM validation_runs "
        "WHERE tenant_id = :t AND document_id = :doc",
        {"t": seeded_tenants["tenant_a"], "doc": ids["document_id"]},
    )
    assert len(runs) == 1
    assert runs[0]["result"] == "FAILED"
    assert runs[0]["rule_set_version"] == "rules/v1"
    assert runs[0]["results"]["passed"] is False
    assert runs[0]["results"]["issues"][0]["code"] == "TEST_LOW_MISSING"

    assert "exception.created" in _audit_actions(test_database_url, str(exception["id"]))
    assert "document.validation_completed" in _audit_actions(test_database_url, ids["document_id"])


async def test_rerun_validation_creates_no_duplicate_exception(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    _ = app_settings
    ids, first = await _run_and_seed_low(test_database_url, seeded_tenants)

    await _run(
        tenant_id=seeded_tenants["tenant_a"],
        ids=ids,
        engine=_engine(code="TEST_LOW_MISSING", severity="LOW", field="invoice_number"),
    )

    rows = _exceptions(test_database_url, seeded_tenants["tenant_a"], ids["document_id"])
    assert len(rows) == 1
    assert str(rows[0]["id"]) == str(first["id"])
    assert _audit_actions(test_database_url, str(first["id"])).count("exception.created") == 1
    runs = _owner_rows(
        test_database_url,
        "SELECT count(*) AS n FROM validation_runs WHERE tenant_id = :t AND document_id = :doc",
        {"t": seeded_tenants["tenant_a"], "doc": ids["document_id"]},
    )
    assert runs[0]["n"] == 2


async def test_resolve_requires_note_then_reopen_audits(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    _ = app_settings
    _ids, exception = await _run_and_seed_low(test_database_url, seeded_tenants)
    exception_id = str(exception["id"])
    actor = seeded_tenants["user_a"]
    tenant = seeded_tenants["tenant_a"]

    await _transition(
        tenant_id=tenant, actor_id=actor, exception_id=exception_id, target="IN_PROGRESS"
    )

    with pytest.raises(AppError) as excinfo:
        await _transition(
            tenant_id=tenant, actor_id=actor, exception_id=exception_id, target="RESOLVED"
        )
    assert excinfo.value.code == "VALIDATION_ERROR"
    assert excinfo.value.status_code == 422

    resolved = await _transition(
        tenant_id=tenant,
        actor_id=actor,
        exception_id=exception_id,
        target="RESOLVED",
        note="corrected invoice received",
    )
    assert resolved["status"] == "RESOLVED"
    assert resolved["resolution_note"] == "corrected invoice received"

    reopened = await _transition(
        tenant_id=tenant, actor_id=actor, exception_id=exception_id, target="OPEN"
    )
    assert reopened["status"] == "OPEN"

    actions = _audit_actions(test_database_url, exception_id)
    assert actions.count("exception.status_changed") == 3
    assert "exception.created" in actions


async def test_critical_dismiss_forbidden_and_medium_dismiss_ok(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    _ = app_settings
    tenant = seeded_tenants["tenant_a"]
    actor = seeded_tenants["user_a"]

    critical_ids = _seed_document(
        test_database_url, tenant_id=tenant, client_id=seeded_tenants["client_a"]
    )
    await _run(
        tenant_id=tenant,
        ids=critical_ids,
        engine=_engine(code="TEST_CRITICAL", severity="CRITICAL"),
    )
    critical = _exceptions(test_database_url, tenant, critical_ids["document_id"])[0]
    with pytest.raises(AppError) as excinfo:
        await _transition(
            tenant_id=tenant,
            actor_id=actor,
            exception_id=str(critical["id"]),
            target="DISMISSED",
            note="trying to dismiss",
        )
    assert excinfo.value.code == "CRITICAL_DISMISS_FORBIDDEN"
    assert excinfo.value.status_code == 409
    assert (
        _exceptions(test_database_url, tenant, critical_ids["document_id"])[0]["status"] == "OPEN"
    )

    medium_ids = _seed_document(
        test_database_url, tenant_id=tenant, client_id=seeded_tenants["client_a"]
    )
    await _run(
        tenant_id=tenant,
        ids=medium_ids,
        engine=_engine(code="TEST_MEDIUM", severity="MEDIUM"),
    )
    medium = _exceptions(test_database_url, tenant, medium_ids["document_id"])[0]

    with pytest.raises(AppError) as no_note:
        await _transition(
            tenant_id=tenant,
            actor_id=actor,
            exception_id=str(medium["id"]),
            target="DISMISSED",
        )
    assert no_note.value.code == "VALIDATION_ERROR"
    assert no_note.value.status_code == 422

    dismissed = await _transition(
        tenant_id=tenant,
        actor_id=actor,
        exception_id=str(medium["id"]),
        target="DISMISSED",
        note="duplicate finding",
    )
    assert dismissed["status"] == "DISMISSED"
    assert dismissed["resolution_note"] == "duplicate finding"


async def test_assign_requires_active_tenant_member(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    _ = app_settings
    _ids, exception = await _run_and_seed_low(test_database_url, seeded_tenants)
    exception_id = uuid.UUID(str(exception["id"]))
    tenant = uuid.UUID(seeded_tenants["tenant_a"])
    actor = uuid.UUID(seeded_tenants["user_a"])

    for outsider in (uuid.uuid4(), uuid.UUID(seeded_tenants["user_b"])):
        with pytest.raises(AppError) as excinfo:
            async with _tenant_session(tenant) as session:
                await assign_exception(
                    session,
                    tenant_id=tenant,
                    actor_id=actor,
                    exception_id=exception_id,
                    assignee_id=outsider,
                )
        assert excinfo.value.code == "ASSIGNEE_NOT_MEMBER"
        assert excinfo.value.status_code == 422

    async with _tenant_session(tenant) as session:
        assigned = await assign_exception(
            session,
            tenant_id=tenant,
            actor_id=actor,
            exception_id=exception_id,
            assignee_id=actor,
        )
    assert str(assigned["assignee_id"]) == str(actor)
    assert "exception.assigned" in _audit_actions(test_database_url, str(exception_id))


async def test_cross_tenant_transition_is_404(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    _ = app_settings
    _ids, exception = await _run_and_seed_low(test_database_url, seeded_tenants)

    with pytest.raises(AppError) as excinfo:
        await _transition(
            tenant_id=seeded_tenants["tenant_b"],
            actor_id=seeded_tenants["user_b"],
            exception_id=str(exception["id"]),
            target="IN_PROGRESS",
        )
    assert excinfo.value.code == "NOT_FOUND"
    assert excinfo.value.status_code == 404

    rows = _exceptions(test_database_url, seeded_tenants["tenant_a"], _ids["document_id"])
    assert rows[0]["status"] == "OPEN"
