"""Message-level processing claims for integration events

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-10

Gate B remediation: concurrent deliveries of the same provider message
under different notification event ids must not ingest twice. The claim
row keyed by (connection_id, provider_message_id) is the database-enforced
owner of a message's processing: one worker claims, others observe
COMPLETED/FAILED or wait; abandoned claims expire and can be retaken.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE integration_message_claims (
            connection_id UUID NOT NULL,
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            provider_message_id TEXT NOT NULL,
            receipt_id UUID NOT NULL,
            status TEXT NOT NULL DEFAULT 'PROCESSING',
            document_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
            last_error TEXT,
            claimed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            completed_at TIMESTAMPTZ,
            CONSTRAINT ck_integration_message_claims_status
                CHECK (status IN ('PROCESSING', 'COMPLETED', 'FAILED')),
            CONSTRAINT uq_integration_message_claims_connection_message
                UNIQUE (connection_id, provider_message_id),
            CONSTRAINT fv_integration_message_claims_tenant_connection
                FOREIGN KEY (tenant_id, connection_id)
                REFERENCES integration_connections (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_integration_message_claims_tenant "
        "ON integration_message_claims (tenant_id, claimed_at)"
    )

    op.execute("ALTER TABLE integration_message_claims ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY integration_message_claims_select ON integration_message_claims "
        f"FOR SELECT USING ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY integration_message_claims_insert ON integration_message_claims "
        f"FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY integration_message_claims_update ON integration_message_claims "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON integration_message_claims TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON integration_message_claims FROM {APP_ROLE}")
    op.execute("DROP TABLE integration_message_claims")
