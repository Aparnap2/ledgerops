"""Tenant-owned external integration connections and their event receipts."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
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

from backend.infrastructure.database.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin

PROVIDERS = ("GMAIL", "MICROSOFT365", "IMAP")
CONNECTION_STATUSES = ("ACTIVE", "PAUSED", "EXPIRED", "REVOKED")
EVENT_STATUSES = ("RECEIVED", "PROCESSING", "COMPLETED", "FAILED")


class IntegrationConnection(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "integration_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_integration_connections_tenant_id"),
        UniqueConstraint(
            "provider", "external_mailbox_id", name="uq_integration_connections_provider_mailbox"
        ),
        CheckConstraint(
            "provider IN ('GMAIL', 'MICROSOFT365', 'IMAP')",
            name="ck_integration_connections_provider",
        ),
        CheckConstraint(
            "status IN ('ACTIVE', 'PAUSED', 'EXPIRED', 'REVOKED')",
            name="ck_integration_connections_status",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    external_mailbox_id: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="ACTIVE")
    history_cursor: Mapped[str | None] = mapped_column(Text)
    watch_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    webhook_secret_hash: Mapped[str | None] = mapped_column(Text)
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default="{}"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class IntegrationEvent(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "integration_events"
    __table_args__ = (
        UniqueConstraint(
            "connection_id", "provider_event_id", name="uq_integration_events_connection_event"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["integration_connections.tenant_id", "integration_connections.id"],
            name="fv_integration_events_tenant_connection",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('RECEIVED', 'PROCESSING', 'COMPLETED', 'FAILED')",
            name="ck_integration_events_status",
        ),
        Index("idx_integration_events_message", "connection_id", "provider_message_id"),
        Index("idx_integration_events_tenant_created", "tenant_id", "created_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    provider_event_id: Mapped[str] = mapped_column(Text, nullable=False)
    provider_message_id: Mapped[str] = mapped_column(Text, nullable=False)
    event_kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="MESSAGE_CHANGED")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="RECEIVED")
    document_ids: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default="[]")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class IntegrationMessageClaim(Base):
    """Database-enforced single owner for processing one provider message."""

    __tablename__ = "integration_message_claims"
    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "provider_message_id",
            name="uq_integration_message_claims_connection_message",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["integration_connections.tenant_id", "integration_connections.id"],
            name="fv_integration_message_claims_tenant_connection",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('PROCESSING', 'COMPLETED', 'FAILED')",
            name="ck_integration_message_claims_status",
        ),
        Index("idx_integration_message_claims_tenant", "tenant_id", "claimed_at"),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    provider_message_id: Mapped[str] = mapped_column(Text, primary_key=True)
    receipt_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="PROCESSING")
    document_ids: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default="[]")
    last_error: Mapped[str | None] = mapped_column(Text)
    claim_token: Mapped[str | None] = mapped_column(Text)
    claim_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AttachmentIngestion(Base):
    """One provider attachment's ingestion identity and resulting document."""

    __tablename__ = "integration_attachment_ingestions"
    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "provider_message_id",
            "provider_attachment_id",
            name="uq_attachment_ingestions_identity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["integration_connections.tenant_id", "integration_connections.id"],
            name="fv_attachment_ingestions_tenant_connection",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_attachment_ingestions_tenant_document",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('PROCESSING', 'COMPLETED', 'FAILED')",
            name="ck_attachment_ingestions_status",
        ),
        Index("idx_attachment_ingestions_tenant", "tenant_id", "created_at"),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    provider_message_id: Mapped[str] = mapped_column(Text, primary_key=True)
    provider_attachment_id: Mapped[str] = mapped_column(Text, primary_key=True)
    document_id: Mapped[uuid.UUID | None] = mapped_column()
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="PROCESSING")
    claim_token: Mapped[str | None] = mapped_column(Text)
    claim_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
