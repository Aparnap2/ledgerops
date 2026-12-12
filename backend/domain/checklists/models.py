"""Checklist persistence models (migration 0026, spec §8 / FR-013)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

CHECKLIST_ITEM_STATUSES = (
    "NOT_REQUESTED",
    "REQUESTED",
    "RECEIVED",
    "UNDER_REVIEW",
    "ACCEPTED",
    "REJECTED",
    "WAIVED",
)


class ChecklistTemplate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "checklist_templates"
    __table_args__ = (UniqueConstraint("tenant_id", "id", name="uq_checklist_templates_tenant_id"),)

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")


class ChecklistTemplateItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "checklist_template_items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_checklist_template_items_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "template_id"],
            ["checklist_templates.tenant_id", "checklist_templates.id"],
            name="fv_checklist_template_items_tenant_template",
            ondelete="CASCADE",
        ),
        Index(
            "idx_checklist_template_items_template",
            "tenant_id",
            "template_id",
            "sequence",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    template_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    document_types: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default="[]")
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    condition: Mapped[str | None] = mapped_column(Text)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class ClientChecklist(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "client_checklists"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_client_checklists_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            name="fv_client_checklists_tenant_client",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "period_id"],
            ["accounting_periods.tenant_id", "accounting_periods.id"],
            name="fv_client_checklists_tenant_period",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "template_id"],
            ["checklist_templates.tenant_id", "checklist_templates.id"],
            name="fv_client_checklists_tenant_template",
            ondelete="RESTRICT",
        ),
        Index("idx_client_checklists_client", "tenant_id", "client_id", "created_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    period_id: Mapped[uuid.UUID | None] = mapped_column()
    template_id: Mapped[uuid.UUID] = mapped_column(nullable=False)


class ChecklistItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "checklist_items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_checklist_items_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "checklist_id",
            "template_item_id",
            name="uq_checklist_items_checklist_template_item",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "checklist_id"],
            ["client_checklists.tenant_id", "client_checklists.id"],
            name="fv_checklist_items_tenant_checklist",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "template_item_id"],
            ["checklist_template_items.tenant_id", "checklist_template_items.id"],
            name="fv_checklist_items_tenant_template_item",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('NOT_REQUESTED', 'REQUESTED', 'RECEIVED', 'UNDER_REVIEW', "
            "'ACCEPTED', 'REJECTED', 'WAIVED')",
            name="ck_checklist_items_status",
        ),
        Index("idx_checklist_items_checklist", "tenant_id", "checklist_id", "status"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    checklist_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    template_item_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="NOT_REQUESTED")
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column()
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    waived_reason: Mapped[str | None] = mapped_column(Text)


class ChecklistEvidence(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "checklist_evidence"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_checklist_evidence_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "checklist_item_id",
            "document_id",
            name="uq_checklist_evidence_item_document",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "checklist_item_id"],
            ["checklist_items.tenant_id", "checklist_items.id"],
            name="fv_checklist_evidence_tenant_item",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_checklist_evidence_tenant_document",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    checklist_item_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    linked_by: Mapped[uuid.UUID | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
