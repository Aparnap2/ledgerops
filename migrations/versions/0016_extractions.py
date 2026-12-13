"""Extractions produced by classify/extract processing runs

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-11

One extraction row per processing run (UNIQUE run_id), produced by the
classify_and_extract worker task (T-2.3). Tenant-composite foreign keys make
cross-tenant references impossible at the database level; RLS scopes the
application role to its tenant context.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE extractions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            document_version_id UUID NOT NULL,
            run_id UUID NOT NULL,
            provider TEXT NOT NULL,
            model_name TEXT,
            prompt_version TEXT,
            schema_version TEXT NOT NULL,
            extracted_data JSONB NOT NULL,
            confidence_data JSONB NOT NULL DEFAULT '{}'::jsonb,
            processing_status TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_extractions_processing_status
                CHECK (processing_status IN ('SUCCEEDED', 'FAILED')),
            CONSTRAINT uq_extractions_run_id UNIQUE (run_id),
            CONSTRAINT fv_extractions_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_extractions_tenant_version
                FOREIGN KEY (tenant_id, document_version_id)
                REFERENCES document_versions (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_extractions_tenant_run
                FOREIGN KEY (tenant_id, run_id)
                REFERENCES processing_runs (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_extractions_document_created "
        "ON extractions (tenant_id, document_id, created_at)"
    )

    op.execute("ALTER TABLE extractions ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY extractions_select ON extractions FOR SELECT USING ({_PREDICATE})")
    op.execute(
        f"CREATE POLICY extractions_insert ON extractions FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY extractions_update ON extractions "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON extractions TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON extractions FROM {APP_ROLE}")
    op.execute("DROP TABLE extractions")
