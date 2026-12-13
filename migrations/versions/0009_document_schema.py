"""Documents and document versions with tenant-composite foreign keys

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-10

Implements the spec §3 documents/document_versions DDL with two consistent
deviations from the M0 patterns already in this codebase:

* ``status`` is TEXT + CHECK (values identical to the spec's
  ``document_status`` enum) instead of a native PG enum, matching how
  memberships role/status are modelled.
* ``period_id`` uses a composite (tenant_id, period_id) FK, which requires
  ``UNIQUE (tenant_id, id)`` on accounting_periods — added here. A document
  therefore cannot reference another tenant's client or period at the
  database level, independent of RLS.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"

STATUSES = (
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
_STATUS_LIST = ", ".join(f"'{s}'" for s in STATUSES)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE accounting_periods "
        "ADD CONSTRAINT uq_accounting_periods_tenant_id_id UNIQUE (tenant_id, id)"
    )

    op.execute(
        f"""
        CREATE TABLE documents (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            client_id UUID,
            period_id UUID,
            document_type TEXT,
            status TEXT NOT NULL DEFAULT 'RECEIVED',
            original_filename TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            storage_key TEXT NOT NULL,
            sha256 CHAR(64) NOT NULL,
            file_size_bytes BIGINT NOT NULL,
            received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            received_from TEXT,
            source_channel TEXT NOT NULL DEFAULT 'WEB',
            created_by UUID REFERENCES users(id) ON DELETE SET NULL,
            metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_documents_status CHECK (status IN ({_STATUS_LIST})),
            CONSTRAINT ck_documents_size_positive CHECK (file_size_bytes > 0),
            CONSTRAINT ck_documents_sha256_format CHECK (sha256 ~ '^[0-9a-f]{{64}}$'),
            CONSTRAINT ck_documents_source_channel
                CHECK (source_channel IN ('WEB', 'EMAIL', 'API')),
            CONSTRAINT uq_documents_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_documents_tenant_client
                FOREIGN KEY (tenant_id, client_id)
                REFERENCES clients (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT fv_documents_tenant_period
                FOREIGN KEY (tenant_id, period_id)
                REFERENCES accounting_periods (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_documents_client_status ON documents (tenant_id, client_id, status)"
    )
    op.execute("CREATE INDEX idx_documents_received ON documents (tenant_id, received_at)")
    op.execute(
        "CREATE INDEX idx_documents_status_received ON documents (tenant_id, status, received_at)"
    )

    op.execute(
        """
        CREATE TABLE document_versions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            version_number INTEGER NOT NULL,
            storage_key TEXT NOT NULL,
            sha256 CHAR(64) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by UUID REFERENCES users(id) ON DELETE SET NULL,
            CONSTRAINT ck_document_versions_number_positive CHECK (version_number > 0),
            CONSTRAINT ck_document_versions_sha256_format CHECK (sha256 ~ '^[0-9a-f]{64}$'),
            CONSTRAINT uq_document_versions_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_document_versions_document_number
                UNIQUE (document_id, version_number),
            CONSTRAINT fv_document_versions_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_document_versions_doc "
        "ON document_versions (tenant_id, document_id, version_number)"
    )

    for table in ("documents", "document_versions"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select ON {table} FOR SELECT USING ({_PREDICATE})")
        op.execute(f"CREATE POLICY {table}_insert ON {table} FOR INSERT WITH CHECK ({_PREDICATE})")
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
            f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
        )
        op.execute(f"CREATE POLICY {table}_delete ON {table} FOR DELETE USING ({_PREDICATE})")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON document_versions FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON documents FROM {APP_ROLE}")
    op.execute("DROP TABLE document_versions")
    op.execute("DROP TABLE documents")
    op.execute(
        "ALTER TABLE accounting_periods "
        "DROP CONSTRAINT IF EXISTS uq_accounting_periods_tenant_id_id"
    )
