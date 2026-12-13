"""Dead-letter queue for tasks that exhausted retries

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-10

A task that fails after all retries lands here instead of vanishing: the
worker failure handler writes one row per dead task with its correlation id,
trace id, sanitized payload summary and exception details. ``tenant_id`` is
nullable for system tasks (invisible to the application role under RLS);
document-pipeline tasks always carry their tenant.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE dead_letter_tasks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID REFERENCES tenants(id) ON DELETE SET NULL,
            task_name TEXT NOT NULL,
            celery_task_id TEXT NOT NULL,
            correlation_id TEXT,
            trace_id TEXT,
            payload TEXT,
            exception_type TEXT,
            exception_message TEXT,
            attempts INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_dead_letter_tenant_created ON dead_letter_tasks (tenant_id, created_at)"
    )
    op.execute("CREATE INDEX idx_dead_letter_correlation ON dead_letter_tasks (correlation_id)")

    op.execute("ALTER TABLE dead_letter_tasks ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY dead_letter_tasks_select ON dead_letter_tasks "
        f"FOR SELECT USING ({_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY dead_letter_tasks_insert ON dead_letter_tasks "
        f"FOR INSERT WITH CHECK ({_PREDICATE})"
    )
    # No UPDATE/DELETE for the app role: DLQ rows are evidence. Pruning is an
    # owner-run retention job.
    op.execute(f"GRANT SELECT, INSERT ON dead_letter_tasks TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON dead_letter_tasks FROM {APP_ROLE}")
    op.execute("DROP TABLE dead_letter_tasks")
