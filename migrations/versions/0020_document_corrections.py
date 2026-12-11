"""Document corrections (T-4.2)

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-11

Immutable human corrections to evidenced extraction values. A correction
never mutates the extraction row: it appends a before/after JSONB record
scoped by tenant-composite foreign keys, and revalidation replays the
corrections over the evidenced values. The application role receives
SELECT/INSERT only -- no UPDATE/DELETE grants -- so rows cannot be edited
or removed through the application role.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE document_corrections (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            extraction_id UUID NOT NULL,
            field_name TEXT NOT NULL,
            before_value JSONB,
            after_value JSONB NOT NULL,
            created_by UUID REFERENCES users(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_document_corrections_field_name
                CHECK (field_name IN ('supplier_name', 'supplier_gstin', 'buyer_name',
                                      'buyer_gstin', 'invoice_number', 'invoice_date',
                                      'due_date', 'currency', 'taxable_value', 'cgst',
                                      'sgst', 'igst', 'grand_total')),
            CONSTRAINT uq_document_corrections_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_document_corrections_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_document_corrections_tenant_extraction
                FOREIGN KEY (tenant_id, extraction_id)
                REFERENCES extractions (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_document_corrections_document_created "
        "ON document_corrections (tenant_id, document_id, created_at)"
    )
    op.execute("ALTER TABLE document_corrections ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY document_corrections_select ON document_corrections "
        f"FOR SELECT USING ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY document_corrections_insert ON document_corrections "
        f"FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT ON document_corrections TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON document_corrections FROM {APP_ROLE}")
    op.execute("DROP TABLE document_corrections")
