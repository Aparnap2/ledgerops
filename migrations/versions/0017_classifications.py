"""Classifications produced by classify/extract processing runs

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-11

One row per classification attempt (T-2.7): the provider's document type
(NULL for UNKNOWN — never guessed), its confidence, and the outcome
(CLASSIFIED / REVIEW_REQUIRED / UNSUPPORTED) the worker acted on.
Tenant-composite foreign keys make cross-tenant references impossible at
the database level; RLS scopes the application role to its tenant context.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE classifications (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            run_id UUID NOT NULL,
            document_type TEXT,
            confidence NUMERIC(5,4),
            outcome TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_classifications_outcome
                CHECK (outcome IN ('CLASSIFIED', 'REVIEW_REQUIRED', 'UNSUPPORTED')),
            CONSTRAINT fv_classifications_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_classifications_tenant_run
                FOREIGN KEY (tenant_id, run_id)
                REFERENCES processing_runs (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_classifications_document "
        "ON classifications (tenant_id, document_id, created_at)"
    )

    op.execute("ALTER TABLE classifications ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY classifications_select ON classifications FOR SELECT USING ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY classifications_insert ON classifications FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY classifications_update ON classifications "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON classifications TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON classifications FROM {APP_ROLE}")
    op.execute("DROP TABLE classifications")
