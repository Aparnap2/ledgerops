"""Tenant-scoped idempotency keys

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-10

A key is unique per (tenant, operation, key). The claim is inserted in the
same transaction as the work it protects, which gives the behaviour we want
for free: a concurrent duplicate blocks on the unique index until the first
request commits, then sees COMPLETED and replays the stored response. If the
first request fails, its transaction rolls back and the second proceeds.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE idempotency_keys (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            operation TEXT NOT NULL,
            key TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'IN_PROGRESS',
            response_status INTEGER,
            response_body JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            completed_at TIMESTAMPTZ,
            expires_at TIMESTAMPTZ NOT NULL,
            CONSTRAINT ck_idempotency_status
                CHECK (status IN ('IN_PROGRESS', 'COMPLETED')),
            CONSTRAINT ck_idempotency_completed_fields CHECK (
                status <> 'COMPLETED'
                OR (response_status IS NOT NULL AND completed_at IS NOT NULL)
            ),
            CONSTRAINT uq_idempotency_scope UNIQUE (tenant_id, operation, key)
        )
        """
    )
    op.execute("CREATE INDEX ix_idempotency_expires ON idempotency_keys (expires_at)")

    predicate = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
    op.execute("ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY")
    for command in ("select", "insert", "update", "delete"):
        using = f"USING ({predicate}) WITH CHECK ({predicate})"
        if command == "select":
            using = f"USING ({predicate})"
        elif command == "insert":
            using = f"WITH CHECK ({predicate})"
        elif command == "delete":
            using = f"USING ({predicate})"
        op.execute(
            f"CREATE POLICY idempotency_keys_{command} ON idempotency_keys FOR {command.upper()} {using}"
        )

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON idempotency_keys TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON idempotency_keys FROM {APP_ROLE}")
    op.execute("DROP TABLE idempotency_keys")
