"""Uploaded financial documents and their immutable versions."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base, UUIDPrimaryKeyMixin

DOCUMENT_STATUSES = (
    "RECEIVED",
    "CLASSIFYING",
    "EXTRACTING",
    "VALIDATING",
    "REVIEW_REQUIRED",
    "APPROVED",
    "EXPORTED",
    "REJECTED",
    "FAILED",
    "ARCHIVED",
)
SOURCE_CHANNELS = ("WEB", "EMAIL", "API")


class Document(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            name="fv_documents_tenant_client",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "period_id"],
            ["accounting_periods.tenant_id", "accounting_periods.id"],
            name="fv_documents_tenant_period",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "status IN ('RECEIVED', 'CLASSIFYING', 'EXTRACTING', 'VALIDATING', "
            "'REVIEW_REQUIRED', 'APPROVED', 'EXPORTED', 'REJECTED', 'FAILED', 'ARCHIVED')",
            name="ck_documents_status",
        ),
        CheckConstraint("file_size_bytes > 0", name="ck_documents_size_positive"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_documents_sha256_format"),
        CheckConstraint(
            "source_channel IN ('WEB', 'EMAIL', 'API')", name="ck_documents_source_channel"
        ),
        Index("idx_documents_client_status", "tenant_id", "client_id", "status"),
        Index("idx_documents_received", "tenant_id", "received_at"),
        Index("idx_documents_status_received", "tenant_id", "status", "received_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    client_id: Mapped[uuid.UUID | None] = mapped_column()
    period_id: Mapped[uuid.UUID | None] = mapped_column()
    document_type: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="RECEIVED")
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(Text, nullable=False)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    received_from: Mapped[str | None] = mapped_column(Text)
    source_channel: Mapped[str] = mapped_column(Text, nullable=False, server_default="WEB")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class DocumentVersion(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_document_versions_tenant_id"),
        UniqueConstraint(
            "document_id", "version_number", name="uq_document_versions_document_number"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_document_versions_tenant_document",
            ondelete="CASCADE",
        ),
        CheckConstraint("version_number > 0", name="ck_document_versions_number_positive"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_document_versions_sha256_format"),
        Index("idx_document_versions_doc", "tenant_id", "document_id", "version_number"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class ProcessingRun(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "processing_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_processing_runs_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_processing_runs_tenant_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_version_id"],
            ["document_versions.tenant_id", "document_versions.id"],
            name="fv_processing_runs_tenant_version",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'SUPERSEDED')",
            name="ck_processing_runs_status",
        ),
        Index("idx_processing_runs_document", "tenant_id", "document_id", "created_at"),
        Index(
            "uq_processing_runs_one_active",
            "document_id",
            unique=True,
            postgresql_where=text("status IN ('QUEUED', 'RUNNING')"),
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="QUEUED")
    correlation_id: Mapped[str | None] = mapped_column(Text)
    error_type: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Claim fencing (migration 0025): per-execution token + monotonic
    # generation + lease expiry; takeover CAS-increments the generation.
    claim_token: Mapped[uuid.UUID | None] = mapped_column()
    claim_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Extraction(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "extractions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_extractions_tenant_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_version_id"],
            ["document_versions.tenant_id", "document_versions.id"],
            name="fv_extractions_tenant_version",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["processing_runs.tenant_id", "processing_runs.id"],
            name="fv_extractions_tenant_run",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "processing_status IN ('SUCCEEDED', 'FAILED')",
            name="ck_extractions_processing_status",
        ),
        UniqueConstraint("run_id", name="uq_extractions_run_id"),
        Index("idx_extractions_document_created", "tenant_id", "document_id", "created_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model_name: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    schema_version: Mapped[str] = mapped_column(Text, nullable=False)
    extracted_data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    confidence_data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 9))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    # OCR provenance (migration 0029): parser identity/version and a hash
    # of the canonical parsed output the extraction was based on.
    ocr_parser: Mapped[str | None] = mapped_column(Text)
    ocr_parser_version: Mapped[str | None] = mapped_column(Text)
    ocr_backend: Mapped[str | None] = mapped_column(Text)
    ocr_output_sha256: Mapped[str | None] = mapped_column(Text)
    processing_status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Classification(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "classifications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_classifications_tenant_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["processing_runs.tenant_id", "processing_runs.id"],
            name="fv_classifications_tenant_run",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "outcome IN ('CLASSIFIED', 'REVIEW_REQUIRED', 'UNSUPPORTED')",
            name="ck_classifications_outcome",
        ),
        Index("idx_classifications_document", "tenant_id", "document_id", "created_at"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_type: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DocumentCorrection(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "document_corrections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_document_corrections_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            name="fv_document_corrections_tenant_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "extraction_id"],
            ["extractions.tenant_id", "extractions.id"],
            name="fv_document_corrections_tenant_extraction",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "field_name IN ('supplier_name', 'supplier_gstin', 'buyer_name', "
            "'buyer_gstin', 'invoice_number', 'invoice_date', "
            "'due_date', 'currency', 'taxable_value', 'cgst', "
            "'sgst', 'igst', 'grand_total')",
            name="ck_document_corrections_field_name",
        ),
        Index(
            "idx_document_corrections_document_created",
            "tenant_id",
            "document_id",
            "created_at",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    extraction_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    field_name: Mapped[str] = mapped_column(Text, nullable=False)
    before_value: Mapped[dict[str, Any] | str | None] = mapped_column(JSONB)
    after_value: Mapped[dict[str, Any] | str] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ProviderCall(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "provider_calls"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["processing_runs.tenant_id", "processing_runs.id"],
            name="fv_provider_calls_tenant_run",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "operation IN ('CLASSIFY', 'EXTRACT')",
            name="ck_provider_calls_operation",
        ),
        CheckConstraint(
            "status IN ('SUCCEEDED', 'FAILED')",
            name="ck_provider_calls_status",
        ),
        Index("idx_provider_calls_tenant_run", "tenant_id", "run_id"),
        Index("idx_provider_calls_tenant_created", "tenant_id", "created_at"),
        UniqueConstraint(
            "run_id",
            "operation",
            "claim_generation",
            name="uq_provider_calls_run_operation_generation",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    requested_model: Mapped[str | None] = mapped_column(Text)
    served_model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    schema_version: Mapped[str | None] = mapped_column(Text)
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(18, 9))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    claim_generation: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error_type: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
