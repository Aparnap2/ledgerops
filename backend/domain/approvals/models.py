"""Human approval decisions (T-4.3, migration 0021).

One row per APPROVE / REJECT / RETURN decision. APPROVE rows carry an
immutable ``approved_data`` snapshot of the evidenced extraction they
approved; REJECT and RETURN rows store a null snapshot (RETURN is the
return-for-correction decision, stored exactly as ``RETURN``).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin

__all__ = ["Approval"]


class Approval(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_approvals_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_approvals_tenant_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "extraction_id"],
            ["extractions.tenant_id", "extractions.id"],
            name="fv_approvals_tenant_extraction",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "validation_run_id"],
            ["validation_runs.tenant_id", "validation_runs.id"],
            name="fv_approvals_tenant_validation_run",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "decision IN ('APPROVE', 'REJECT', 'RETURN')",
            name="ck_approvals_decision",
        ),
        Index("idx_approvals_document_created", "tenant_id", "document_id", "created_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    reviewer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    comments: Mapped[str | None] = mapped_column(Text)
    approved_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    extraction_id: Mapped[uuid.UUID | None] = mapped_column()
    validation_run_id: Mapped[uuid.UUID | None] = mapped_column()
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
