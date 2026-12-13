"""Tasks (T-3.5)

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-11

Tenant work tasks (spec section 6.4) that may be linked to a document
and/or a review exception. Tenant-composite foreign keys make cross-tenant
references impossible at the database level; RLS scopes the application
role to its tenant context.

``exceptions`` (0018) has no ``UNIQUE (tenant_id, id)`` target for the
composite foreign key below, so it is added here before the new table.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE exceptions ADD CONSTRAINT uq_exceptions_tenant_id UNIQUE (tenant_id, id)"
    )
    op.execute(
        """
        CREATE TABLE tasks (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            title TEXT NOT NULL,
            description TEXT,
            status TEXT NOT NULL DEFAULT 'TODO',
            assignee_id UUID REFERENCES users(id) ON DELETE SET NULL,
            document_id UUID,
            exception_id UUID,
            due_at TIMESTAMPTZ,
            created_by UUID REFERENCES users(id) ON DELETE SET NULL,
            cancelled_reason TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_tasks_status
                CHECK (status IN ('TODO', 'IN_PROGRESS', 'BLOCKED', 'DONE', 'CANCELLED')),
            CONSTRAINT uq_tasks_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_tasks_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_tasks_tenant_exception
                FOREIGN KEY (tenant_id, exception_id)
                REFERENCES exceptions (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX idx_tasks_tenant_status_due_at ON tasks (tenant_id, status, due_at)")
    op.execute(
        "CREATE INDEX idx_tasks_tenant_assignee_status ON tasks (tenant_id, assignee_id, status)"
    )
    op.execute("ALTER TABLE tasks ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tasks_select ON tasks FOR SELECT USING ({_PREDICATE})")
    op.execute(f"CREATE POLICY tasks_insert ON tasks FOR INSERT WITH CHECK ({_PREDICATE})")
    op.execute(
        f"CREATE POLICY tasks_update ON tasks "
        f"FOR UPDATE USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"CREATE POLICY tasks_delete ON tasks FOR DELETE USING ({_PREDICATE})")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON tasks TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON tasks FROM {APP_ROLE}")
    op.execute("DROP TABLE tasks")
    op.execute("ALTER TABLE exceptions DROP CONSTRAINT IF EXISTS uq_exceptions_tenant_id")
