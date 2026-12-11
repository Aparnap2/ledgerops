"""Metric snapshots (T-5.2, spec §14)

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-11

Point-in-time captures of dashboard metrics plus baseline/ROI inputs and
outputs, so pilot-vs-baseline comparisons are reproducible after the fact.
ROI figures keep capacity released (hours) separate from cash savings.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE metric_snapshots (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            period_start DATE NOT NULL,
            period_end DATE NOT NULL,
            metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
            roi JSONB NOT NULL DEFAULT '{}'::jsonb,
            baseline JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_by UUID,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_metric_snapshots_period CHECK (period_end >= period_start)
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_metric_snapshots_period "
        "ON metric_snapshots (tenant_id, period_start, created_at)"
    )
    op.execute("ALTER TABLE metric_snapshots ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY metric_snapshots_select ON metric_snapshots FOR SELECT USING ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY metric_snapshots_insert ON metric_snapshots FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY metric_snapshots_update ON metric_snapshots FOR UPDATE "
        f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY metric_snapshots_delete ON metric_snapshots FOR DELETE USING ({_PREDICATE})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON metric_snapshots TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON metric_snapshots FROM {APP_ROLE}")
    op.execute("DROP TABLE metric_snapshots")
