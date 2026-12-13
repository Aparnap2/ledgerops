"""Transactional outbox and processed-events ledger

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-10

Domain writers INSERT outbox rows inside their business transaction; a relay
then publishes them (FOR UPDATE SKIP LOCKED claim → publish → mark DONE).
Consumers record processed event ids in ``processed_events`` so redelivery
is safe. The relay connects as the migration owner — it is a cross-tenant
publisher by design and must never be reachable from the API process.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE outbox_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            aggregate_type TEXT NOT NULL,
            aggregate_id UUID NOT NULL,
            event_type TEXT NOT NULL,
            payload JSONB NOT NULL DEFAULT '{}'::jsonb,
            correlation_id TEXT,
            traceparent TEXT,
            status TEXT NOT NULL DEFAULT 'PENDING',
            attempts INTEGER NOT NULL DEFAULT 0,
            available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            locked_at TIMESTAMPTZ,
            locked_by TEXT,
            last_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            processed_at TIMESTAMPTZ,
            CONSTRAINT ck_outbox_events_status
                CHECK (status IN ('PENDING', 'PROCESSING', 'DONE', 'FAILED')),
            CONSTRAINT ck_outbox_events_done_fields CHECK (
                status <> 'DONE' OR processed_at IS NOT NULL
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_outbox_pending ON outbox_events (status, available_at, created_at)"
    )
    op.execute(
        "CREATE INDEX idx_outbox_tenant_aggregate "
        "ON outbox_events (tenant_id, aggregate_type, aggregate_id)"
    )

    op.execute(
        """
        CREATE TABLE processed_events (
            event_id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_processed_events_tenant ON processed_events (tenant_id, created_at)"
    )

    for table in ("outbox_events", "processed_events"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select ON {table} FOR SELECT USING ({_PREDICATE})")
        op.execute(f"CREATE POLICY {table}_insert ON {table} FOR INSERT WITH CHECK ({_PREDICATE})")
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
            f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON processed_events FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON outbox_events FROM {APP_ROLE}")
    op.execute("DROP TABLE processed_events")
    op.execute("DROP TABLE outbox_events")
