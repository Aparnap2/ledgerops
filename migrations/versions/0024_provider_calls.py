"""Provider call ledger

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-11

Gate V remediation: one row per classify/extract provider call (success or
failure) so spend, latency, attempts and served model are auditable per
processing run. Also widens ``extractions.cost_usd`` to ``NUMERIC(18, 9)``
to match the ledger precision. Tenant-composite foreign keys make
cross-tenant references impossible; RLS scopes the application role.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE provider_calls (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            run_id UUID NOT NULL,
            operation TEXT NOT NULL,
            provider TEXT NOT NULL,
            requested_model TEXT,
            served_model TEXT,
            prompt_version TEXT,
            schema_version TEXT,
            tokens_in INTEGER,
            tokens_out INTEGER,
            cost_usd NUMERIC(18, 9),
            latency_ms INTEGER,
            attempts INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL,
            error_type TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_provider_calls_operation
                CHECK (operation IN ('CLASSIFY', 'EXTRACT')),
            CONSTRAINT ck_provider_calls_status
                CHECK (status IN ('SUCCEEDED', 'FAILED')),
            CONSTRAINT fv_provider_calls_tenant_run
                FOREIGN KEY (tenant_id, run_id)
                REFERENCES processing_runs (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX idx_provider_calls_tenant_run ON provider_calls (tenant_id, run_id)")
    op.execute(
        "CREATE INDEX idx_provider_calls_tenant_created ON provider_calls (tenant_id, created_at)"
    )

    op.execute("ALTER TABLE provider_calls ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY provider_calls_select ON provider_calls FOR SELECT USING ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY provider_calls_insert ON provider_calls FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY provider_calls_update ON provider_calls "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON provider_calls TO {APP_ROLE}")

    op.execute("ALTER TABLE extractions ALTER COLUMN cost_usd TYPE NUMERIC(18, 9)")


def downgrade() -> None:
    op.execute("ALTER TABLE extractions ALTER COLUMN cost_usd TYPE NUMERIC(14, 6)")
    op.execute(f"REVOKE ALL ON provider_calls FROM {APP_ROLE}")
    op.execute("DROP TABLE provider_calls")
