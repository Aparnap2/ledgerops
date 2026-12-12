"""Document transitions: locked update + audit in one transaction."""

import hashlib
import uuid
from typing import Any

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from backend.application.policies import TenantRole
from backend.application.services.document_transitions import transition_document
from backend.domain.workflows.state_machine import DocumentStatus, TransitionContext
from backend.infrastructure.database.session import session_factory, set_tenant_context
from backend.infrastructure.errors import AppError

pytestmark = pytest.mark.integration


def _insert_document(
    test_database_url: URL,
    *,
    tenant_id: str,
    client_id: str,
    status: str = "RECEIVED",
) -> str:
    document_id = str(uuid.uuid4())
    sha256 = hashlib.sha256(f"transition-{document_id}".encode()).hexdigest()
    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO documents "
                "(id, tenant_id, client_id, status, original_filename, mime_type, "
                " storage_key, sha256, file_size_bytes) "
                "VALUES (:id, :t, :c, :status, 'bill.pdf', 'application/pdf', :key, :sha, 1234)"
            ),
            {
                "id": document_id,
                "t": tenant_id,
                "c": client_id,
                "status": status,
                "key": f"{tenant_id}/documents/{sha256}",
                "sha": sha256,
            },
        )
    engine.dispose()
    return document_id


def _db_value(test_database_url: URL, sql: str, params: dict[str, object]) -> object:
    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        value = conn.execute(text(sql), params).scalar_one()
    engine.dispose()
    return value


def _audit_row(test_database_url: URL, document_id: str) -> dict[str, Any] | None:
    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT actor_type, before_data, after_data FROM audit_events "
                    "WHERE resource_id = :id AND action = 'document.status_changed'"
                ),
                {"id": document_id},
            )
            .mappings()
            .first()
        )
    engine.dispose()
    return dict(row) if row is not None else None


async def _transition(
    *,
    tenant_id: str,
    actor: TransitionContext,
    document_id: str,
    target: DocumentStatus,
) -> dict[str, Any]:
    async with session_factory()() as session:
        await set_tenant_context(session, uuid.UUID(tenant_id))
        try:
            return await transition_document(
                session,
                tenant_id=uuid.UUID(tenant_id),
                actor=actor,
                document_id=document_id,
                target=target,
            )
        except BaseException:
            await session.rollback()
            raise


async def test_system_transition_persists_with_audit(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    document_id = _insert_document(
        test_database_url,
        tenant_id=seeded_tenants["tenant_a"],
        client_id=seeded_tenants["client_a"],
    )

    result = await _transition(
        tenant_id=seeded_tenants["tenant_a"],
        actor=TransitionContext(actor_id=None, actor_type="SYSTEM", role=None),
        document_id=document_id,
        target=DocumentStatus.CLASSIFYING,
    )

    assert result["status"] == "CLASSIFYING"
    assert (
        _db_value(
            test_database_url,
            "SELECT status FROM documents WHERE id = :id",
            {"id": document_id},
        )
        == "CLASSIFYING"
    )
    audit_row = _audit_row(test_database_url, document_id)
    assert audit_row is not None
    assert audit_row["actor_type"] == "SYSTEM"
    assert audit_row["before_data"] == {"status": "RECEIVED"}
    assert audit_row["after_data"] == {"status": "CLASSIFYING"}


async def test_illegal_transition_is_409_and_leaves_no_trace(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    document_id = _insert_document(
        test_database_url,
        tenant_id=seeded_tenants["tenant_a"],
        client_id=seeded_tenants["client_a"],
    )

    with pytest.raises(AppError) as excinfo:
        await _transition(
            tenant_id=seeded_tenants["tenant_a"],
            actor=TransitionContext(actor_id=None, actor_type="SYSTEM", role=None),
            document_id=document_id,
            target=DocumentStatus.APPROVED,
        )

    assert excinfo.value.code == "INVALID_TRANSITION"
    assert excinfo.value.status_code == 409
    assert (
        _db_value(
            test_database_url,
            "SELECT status FROM documents WHERE id = :id",
            {"id": document_id},
        )
        == "RECEIVED"
    )
    assert _audit_row(test_database_url, document_id) is None


async def test_approval_by_bookkeeper_is_403(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    document_id = _insert_document(
        test_database_url,
        tenant_id=seeded_tenants["tenant_a"],
        client_id=seeded_tenants["client_a"],
        status="REVIEW_REQUIRED",
    )

    with pytest.raises(AppError) as excinfo:
        await _transition(
            tenant_id=seeded_tenants["tenant_a"],
            actor=TransitionContext(
                actor_id=uuid.UUID(seeded_tenants["user_a"]),
                actor_type="USER",
                role=TenantRole.BOOKKEEPER,
            ),
            document_id=document_id,
            target=DocumentStatus.APPROVED,
        )

    assert excinfo.value.code == "FORBIDDEN"
    assert excinfo.value.status_code == 403
    assert (
        _db_value(
            test_database_url,
            "SELECT status FROM documents WHERE id = :id",
            {"id": document_id},
        )
        == "REVIEW_REQUIRED"
    )
    assert _audit_row(test_database_url, document_id) is None


async def test_cross_tenant_document_is_404(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    document_id = _insert_document(
        test_database_url,
        tenant_id=seeded_tenants["tenant_a"],
        client_id=seeded_tenants["client_a"],
    )

    with pytest.raises(AppError) as excinfo:
        await _transition(
            tenant_id=seeded_tenants["tenant_b"],
            actor=TransitionContext(actor_id=None, actor_type="SYSTEM", role=None),
            document_id=document_id,
            target=DocumentStatus.CLASSIFYING,
        )

    assert excinfo.value.code == "NOT_FOUND"
    assert excinfo.value.status_code == 404
    assert (
        _db_value(
            test_database_url,
            "SELECT status FROM documents WHERE id = :id",
            {"id": document_id},
        )
        == "RECEIVED"
    )
    assert _audit_row(test_database_url, document_id) is None


async def test_retry_by_system_actor_is_denied_atomically(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    document_id = _insert_document(
        test_database_url,
        tenant_id=seeded_tenants["tenant_a"],
        client_id=seeded_tenants["client_a"],
        status="FAILED",
    )
    before_audits = _db_value(
        test_database_url,
        "SELECT count(*) FROM audit_events WHERE resource_id = :id",
        {"id": document_id},
    )

    with pytest.raises(AppError) as error:
        await _transition(
            tenant_id=seeded_tenants["tenant_a"],
            actor=TransitionContext(actor_id=None, actor_type="SYSTEM", role=TenantRole.OWNER),
            document_id=document_id,
            target=DocumentStatus.RECEIVED,
        )

    assert error.value.code == "FORBIDDEN"
    assert error.value.status_code == 403
    # Atomic denial: status and audit trail unchanged.
    assert (
        _db_value(
            test_database_url,
            "SELECT status FROM documents WHERE id = :id",
            {"id": document_id},
        )
        == "FAILED"
    )
    assert (
        _db_value(
            test_database_url,
            "SELECT count(*) FROM audit_events WHERE resource_id = :id",
            {"id": document_id},
        )
        == before_audits
    )


async def test_retry_by_authorized_user_succeeds_with_audit(
    app_settings: object, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    document_id = _insert_document(
        test_database_url,
        tenant_id=seeded_tenants["tenant_a"],
        client_id=seeded_tenants["client_a"],
        status="FAILED",
    )

    record = await _transition(
        tenant_id=seeded_tenants["tenant_a"],
        actor=TransitionContext(
            actor_id=uuid.UUID(seeded_tenants["user_a"]),
            actor_type="USER",
            role=TenantRole.BOOKKEEPER,
        ),
        document_id=document_id,
        target=DocumentStatus.RECEIVED,
    )

    assert record["status"] == "RECEIVED"
    audit = _audit_row(test_database_url, document_id)
    assert audit is not None
    assert audit["actor_type"] == "USER"
    assert audit["before_data"] == {"status": "FAILED"}
    assert audit["after_data"] == {"status": "RECEIVED"}
