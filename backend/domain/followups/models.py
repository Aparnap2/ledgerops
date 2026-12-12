"""Follow-up persistence models (migration 0027, SOP-007)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

FOLLOW_UP_STATUSES = (
    "DRAFT",
    "APPROVED",
    "SENT",
    "DELIVERED",
    "RESPONDED",
    "CLOSED",
    "SEND_FAILED",
)
FOLLOW_UP_EVENT_TYPES = (
    "CREATED",
    "APPROVED",
    "SENT",
    "DELIVERY_RECORDED",
    "RESPONSE_RECORDED",
    "CLOSED",
    "SEND_FAILED",
)


class FollowUp(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "follow_ups"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_follow_ups_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            name="fv_follow_ups_tenant_client",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "checklist_id"],
            ["client_checklists.tenant_id", "client_checklists.id"],
            name="fv_follow_ups_tenant_checklist",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "checklist_item_id"],
            ["checklist_items.tenant_id", "checklist_items.id"],
            name="fv_follow_ups_tenant_checklist_item",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "closed_by_document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_follow_ups_tenant_document",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "status IN ('DRAFT', 'APPROVED', 'SENT', 'DELIVERED', 'RESPONDED', "
            "'CLOSED', 'SEND_FAILED')",
            name="ck_follow_ups_status",
        ),
        CheckConstraint("channel IN ('EMAIL')", name="ck_follow_ups_channel"),
        Index("idx_follow_ups_client_status", "tenant_id", "client_id", "status", "created_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    client_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    checklist_id: Mapped[uuid.UUID | None] = mapped_column()
    checklist_item_id: Mapped[uuid.UUID | None] = mapped_column()
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    channel: Mapped[str] = mapped_column(Text, nullable=False, server_default="EMAIL")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="DRAFT")
    created_by: Mapped[uuid.UUID | None] = mapped_column()
    approved_by: Mapped[uuid.UUID | None] = mapped_column()
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by_document_id: Mapped[uuid.UUID | None] = mapped_column()


class FollowUpEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "follow_up_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_follow_up_events_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "follow_up_id"],
            ["follow_ups.tenant_id", "follow_ups.id"],
            name="fv_follow_up_events_tenant_follow_up",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "event_type IN ('CREATED', 'APPROVED', 'SENT', 'DELIVERY_RECORDED', "
            "'RESPONSE_RECORDED', 'CLOSED', 'SEND_FAILED')",
            name="ck_follow_up_events_type",
        ),
        Index("idx_follow_up_events_follow_up", "tenant_id", "follow_up_id", "created_at"),
        Index(
            "uq_follow_up_events_provider_message",
            "tenant_id",
            "provider_message_id",
            unique=True,
            postgresql_where=text("provider_message_id IS NOT NULL"),
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    follow_up_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    provider_message_id: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default="now()"
    )
