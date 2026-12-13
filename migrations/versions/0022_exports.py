"""Exports (T-4.4)

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-11

Approval-gated CSV/JSON exports of the approved snapshot (FR-015/FR-017,
spec section 3.2 exports table, hardened per section 3.3). ``approvals``
(0021) carries ``UNIQUE (tenant_id, id)`` for the composite foreign key
below. An export row records the generated artifact (storage key + content
hash) or the failure that prevented it; the approval snapshot it was
generated from is immutable, so re-exports stay byte-stable.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE exports (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            approval_id UUID NOT NULL,
            export_format TEXT NOT NULL,
            storage_key TEXT,
            content_hash CHAR(64),
            status TEXT NOT NULL DEFAULT 'PENDING',
            idempotency_key TEXT NOT NULL,
            error TEXT,
            created_by UUID REFERENCES users(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_exports_format CHECK (export_format IN ('CSV', 'JSON')),
            CONSTRAINT ck_exports_status
                CHECK (status IN ('PENDING', 'SUCCEEDED', 'FAILED')),
            CONSTRAINT uq_exports_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_exports_tenant_idempotency
                UNIQUE (tenant_id, idempotency_key),
            CONSTRAINT fv_exports_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_exports_tenant_approval
                FOREIGN KEY (tenant_id, approval_id)
                REFERENCES approvals (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_exports_tenant_document_created "
        "ON exports (tenant_id, document_id, created_at)"
    )
    op.execute("ALTER TABLE exports ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY exports_select ON exports FOR SELECT USING ({_PREDICATE})")
    op.execute(f"CREATE POLICY exports_insert ON exports FOR INSERT WITH CHECK ({_PREDICATE})")
    op.execute(
        f"CREATE POLICY exports_update ON exports "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON exports TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON exports FROM {APP_ROLE}")
    op.execute("DROP TABLE exports")
