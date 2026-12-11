"""Lease fencing for message claims and attachment-level ingestion identity

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-10

Gate B remediation 2: a claim row alone does not fence stale workers.
Claims gain a per-execution ``claim_token`` plus a monotonic
``claim_generation``; heartbeat/finish are conditional on both.
``integration_attachment_ingestions`` records one row per
(connection, provider message, provider attachment) linked to the
resulting document, making attachment ingestion independently idempotent
across crashes, retries and takeovers.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE integration_message_claims "
        "ADD COLUMN claim_token TEXT, "
        "ADD COLUMN claim_generation BIGINT NOT NULL DEFAULT 0"
    )

    op.execute(
        """
        CREATE TABLE integration_attachment_ingestions (
            connection_id UUID NOT NULL,
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            provider_message_id TEXT NOT NULL,
            provider_attachment_id TEXT NOT NULL,
            document_id UUID,
            status TEXT NOT NULL DEFAULT 'PROCESSING',
            claim_token TEXT,
            claim_generation BIGINT NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_attachment_ingestions_status
                CHECK (status IN ('PROCESSING', 'COMPLETED', 'FAILED')),
            CONSTRAINT uq_attachment_ingestions_identity
                UNIQUE (connection_id, provider_message_id, provider_attachment_id),
            CONSTRAINT fv_attachment_ingestions_tenant_connection
                FOREIGN KEY (tenant_id, connection_id)
                REFERENCES integration_connections (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_attachment_ingestions_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_attachment_ingestions_tenant "
        "ON integration_attachment_ingestions (tenant_id, created_at)"
    )

    op.execute("ALTER TABLE integration_attachment_ingestions ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY integration_attachment_ingestions_select "
        f"ON integration_attachment_ingestions FOR SELECT USING ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY integration_attachment_ingestions_insert "
        f"ON integration_attachment_ingestions FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY integration_attachment_ingestions_update "
        f"ON integration_attachment_ingestions FOR UPDATE USING ({_PREDICATE}) "
        f"WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON integration_attachment_ingestions TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON integration_attachment_ingestions FROM {APP_ROLE}")
    op.execute("DROP TABLE integration_attachment_ingestions")
    op.execute(
        "ALTER TABLE integration_message_claims "
        "DROP COLUMN claim_generation, DROP COLUMN claim_token"
    )
