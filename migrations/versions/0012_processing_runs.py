"""Processing runs for documents

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-10

One active run per document is enforced two ways: a partial unique index
(at most one QUEUED/RUNNING row per document) and the reprocess endpoint's
row lock + status recheck. Superseded runs stay as history.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE processing_runs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            document_version_id UUID NOT NULL,
            status TEXT NOT NULL DEFAULT 'QUEUED',
            correlation_id TEXT,
            error_type TEXT,
            error_message TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            started_at TIMESTAMPTZ,
            finished_at TIMESTAMPTZ,
            CONSTRAINT ck_processing_runs_status
                CHECK (status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'SUPERSEDED')),
            CONSTRAINT uq_processing_runs_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_processing_runs_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_processing_runs_tenant_version
                FOREIGN KEY (tenant_id, document_version_id)
                REFERENCES document_versions (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_processing_runs_one_active "
        "ON processing_runs (document_id) "
        "WHERE status IN ('QUEUED', 'RUNNING')"
    )
    op.execute(
        "CREATE INDEX idx_processing_runs_document "
        "ON processing_runs (tenant_id, document_id, created_at)"
    )

    op.execute("ALTER TABLE processing_runs ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY processing_runs_select ON processing_runs FOR SELECT USING ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY processing_runs_insert ON processing_runs "
        f"FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY processing_runs_update ON processing_runs "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY processing_runs_delete ON processing_runs FOR DELETE USING ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON processing_runs TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON processing_runs FROM {APP_ROLE}")
    op.execute("DROP TABLE processing_runs")
