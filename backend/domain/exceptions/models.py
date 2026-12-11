"""Validation runs and review exceptions (T-3.4, migration 0018)."""

import uuid
from typing import Any, cast

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.domain.documents.models import Extraction
from backend.infrastructure.database.base import (
    Base,
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)

__all__ = [
    "DocumentException",
    "ExceptionRecord",
    "ValidationRun",
]

# Migration 0018 adds UNIQUE (tenant_id, id) to extractions (0016 omitted
# it) so the composite foreign keys below have a target. The constraint
# belongs to the extractions model, which is outside this task's owned
# files; register it here -- guarded, so a later model-side addition is a
# no-op -- to keep the metadata in step with the migrated schema.
_extractions_table = cast(Table, Extraction.__table__)
if "uq_extractions_tenant_id" not in {c.name for c in _extractions_table.constraints}:
    _extractions_table.append_constraint(
        UniqueConstraint("tenant_id", "id", name="uq_extractions_tenant_id")
    )


class ValidationRun(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "validation_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_validation_runs_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_validation_runs_tenant_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "extraction_id"],
            ["extractions.tenant_id", "extractions.id"],
            name="fv_validation_runs_tenant_extraction",
            ondelete="CASCADE",
        ),
        CheckConstraint("result IN ('PASSED', 'FAILED')", name="ck_validation_runs_result"),
        Index("idx_validation_runs_document_created", "tenant_id", "document_id", "created_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    extraction_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    rule_set_version: Mapped[str] = mapped_column(Text, nullable=False)
    result: Mapped[str] = mapped_column(Text, nullable=False)
    results: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class ExceptionRecord(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "exceptions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_exceptions_tenant_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "extraction_id"],
            ["extractions.tenant_id", "extractions.id"],
            name="fv_exceptions_tenant_extraction",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "validation_run_id"],
            ["validation_runs.tenant_id", "validation_runs.id"],
            name="fv_exceptions_tenant_validation_run",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "severity IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')",
            name="ck_exceptions_severity",
        ),
        CheckConstraint(
            "status IN ('OPEN', 'IN_PROGRESS', 'WAITING_FOR_CLIENT', 'RESOLVED', 'DISMISSED')",
            name="ck_exceptions_status",
        ),
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "code",
            "extraction_id",
            name="uq_exceptions_document_code_extraction",
        ),
        Index("idx_exceptions_tenant_document_status", "tenant_id", "document_id", "status"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    extraction_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    validation_run_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    code: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="OPEN")
    field: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    resolution_note: Mapped[str | None] = mapped_column(Text)


# The table is ``exceptions``; ``DocumentException`` is the natural domain
# name and is kept as an alias for callers that reach for it.
DocumentException = ExceptionRecord
