"""Human approval decisions (T-4.3)

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-11

One row per human decision on a document: APPROVE (with an immutable
snapshot of the evidenced extraction in ``approved_data``), REJECT, or
RETURN (return-for-correction semantics; the stored decision value is
exactly ``RETURN``). Tenant-composite foreign keys make cross-tenant
references impossible at the database level. Approval rows are immutable
for the application role: it may SELECT and INSERT, and UPDATE only the
``superseded_at`` column (a later decision superseding this one); every
other column is insert-only.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE approvals (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            reviewer_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            decision TEXT NOT NULL,
            comments TEXT,
            approved_data JSONB,
            extraction_id UUID,
            validation_run_id UUID,
            superseded_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_approvals_decision
                CHECK (decision IN ('APPROVE', 'REJECT', 'RETURN')),
            CONSTRAINT uq_approvals_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_approvals_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_approvals_tenant_extraction
                FOREIGN KEY (tenant_id, extraction_id)
                REFERENCES extractions (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_approvals_tenant_validation_run
                FOREIGN KEY (tenant_id, validation_run_id)
                REFERENCES validation_runs (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_approvals_document_created "
        "ON approvals (tenant_id, document_id, created_at)"
    )
    op.execute("ALTER TABLE approvals ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY approvals_select ON approvals FOR SELECT USING ({_PREDICATE})")
    op.execute(f"CREATE POLICY approvals_insert ON approvals FOR INSERT WITH CHECK ({_PREDICATE})")
    op.execute(
        f"CREATE POLICY approvals_update ON approvals "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    # Immutable: no blanket UPDATE/DELETE for the application role. The one
    # permitted mutation is stamping superseded_at when a later decision
    # supersedes this approval.
    op.execute(f"GRANT SELECT, INSERT ON approvals TO {APP_ROLE}")
    op.execute(f"GRANT UPDATE (superseded_at) ON approvals TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON approvals FROM {APP_ROLE}")
    op.execute("DROP TABLE approvals")
