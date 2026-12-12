"""Export record model mirroring the ``exports`` table (0022).

Field names mirror the database columns exactly (``export_format`` here is
``format`` on the wire; the API schema aliases it). ``model_dump(mode="json")``
gives the JSON-safe dict the service returns and stores as the idempotency
response body.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel
from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base


class ExportFormat(StrEnum):
    """Wire/storage format of a generated export artifact."""

    CSV = "CSV"
    JSON = "JSON"


class ExportStatus(StrEnum):
    """Lifecycle of one export job row."""

    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class ExportRecord(BaseModel):
    """One row of the ``exports`` table."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    document_id: uuid.UUID
    approval_id: uuid.UUID
    export_format: ExportFormat
    storage_key: str | None = None
    content_hash: str | None = None
    status: ExportStatus
    idempotency_key: str
    error: str | None = None
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class Export(Base):
    """SQLAlchemy model for alembic parity (service uses raw SQL + ExportRecord DTO)."""

    __tablename__ = "exports"
    __table_args__ = (
        CheckConstraint("export_format IN ('CSV', 'JSON')", name="ck_exports_format"),
        CheckConstraint("status IN ('PENDING', 'SUCCEEDED', 'FAILED')", name="ck_exports_status"),
        UniqueConstraint("tenant_id", "id", name="uq_exports_tenant_id"),
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_exports_tenant_idempotency"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_exports_tenant_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "approval_id"],
            ["approvals.tenant_id", "approvals.id"],
            name="fv_exports_tenant_approval",
            ondelete="RESTRICT",
        ),
        Index("idx_exports_tenant_document_created", "tenant_id", "document_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    approval_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    export_format: Mapped[str] = mapped_column(Text, nullable=False)
    storage_key: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str | None] = mapped_column(CHAR(64))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="PENDING")
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
