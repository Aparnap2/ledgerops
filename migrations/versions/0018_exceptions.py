"""Exceptions and validation runs (T-3.4)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-11

``validation_runs`` records one deterministic-validation attempt over one
extraction; ``exceptions`` are the actionable findings it produced (spec
S6.3). Tenant-composite foreign keys make cross-tenant references
impossible at the database level; RLS scopes the application role to its
tenant context. The unique constraint on exceptions guarantees a retried
validation never creates a duplicate open exception for the same issue.

``extractions`` (0016) has no ``UNIQUE (tenant_id, id)`` target for the
composite foreign keys below, so it is added here before the new tables.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE extractions ADD CONSTRAINT uq_extractions_tenant_id UNIQUE (tenant_id, id)"
    )
    op.execute(
        """
        CREATE TABLE validation_runs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            extraction_id UUID NOT NULL,
            rule_set_version TEXT NOT NULL,
            result TEXT NOT NULL,
            results JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_validation_runs_result
                CHECK (result IN ('PASSED', 'FAILED')),
            CONSTRAINT uq_validation_runs_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_validation_runs_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_validation_runs_tenant_extraction
                FOREIGN KEY (tenant_id, extraction_id)
                REFERENCES extractions (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_validation_runs_document_created "
        "ON validation_runs (tenant_id, document_id, created_at)"
    )
    op.execute("ALTER TABLE validation_runs ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY validation_runs_select ON validation_runs FOR SELECT USING ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY validation_runs_insert ON validation_runs "
        f"FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY validation_runs_update ON validation_runs "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON validation_runs TO {APP_ROLE}")

    op.execute(
        """
        CREATE TABLE exceptions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            document_id UUID NOT NULL,
            extraction_id UUID NOT NULL,
            validation_run_id UUID NOT NULL,
            code TEXT NOT NULL,
            severity TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'OPEN',
            field TEXT,
            message TEXT NOT NULL,
            evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
            assignee_id UUID REFERENCES users(id) ON DELETE SET NULL,
            resolution_note TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_exceptions_severity
                CHECK (severity IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
            CONSTRAINT ck_exceptions_status
                CHECK (status IN ('OPEN', 'IN_PROGRESS', 'WAITING_FOR_CLIENT',
                                  'RESOLVED', 'DISMISSED')),
            CONSTRAINT uq_exceptions_document_code_extraction
                UNIQUE (tenant_id, document_id, code, extraction_id),
            CONSTRAINT fv_exceptions_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_exceptions_tenant_extraction
                FOREIGN KEY (tenant_id, extraction_id)
                REFERENCES extractions (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_exceptions_tenant_validation_run
                FOREIGN KEY (tenant_id, validation_run_id)
                REFERENCES validation_runs (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_exceptions_tenant_document_status "
        "ON exceptions (tenant_id, document_id, status)"
    )
    op.execute("ALTER TABLE exceptions ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY exceptions_select ON exceptions FOR SELECT USING ({_PREDICATE})")
    op.execute(
        f"CREATE POLICY exceptions_insert ON exceptions FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY exceptions_update ON exceptions "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON exceptions TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON exceptions FROM {APP_ROLE}")
    op.execute("DROP TABLE exceptions")
    op.execute(f"REVOKE ALL ON validation_runs FROM {APP_ROLE}")
    op.execute("DROP TABLE validation_runs")
    op.execute("ALTER TABLE extractions DROP CONSTRAINT IF EXISTS uq_extractions_tenant_id")
