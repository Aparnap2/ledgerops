"""Follow-ups (T-4.7, FR-014 / SOP-007)

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-11

Missing-document follow-up lifecycle: draft -> approve -> send ->
delivery -> response -> close. Send requires prior approval; close
requires linkage to a received document. Delivery/response callbacks are
deduplicated by provider message id (partial unique index), so a
duplicate webhook cannot close a follow-up twice. Tenant-composite
foreign keys + RLS throughout.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY {table}_select ON {table} FOR SELECT USING ({_PREDICATE})")
    op.execute(f"CREATE POLICY {table}_insert ON {table} FOR INSERT WITH CHECK ({_PREDICATE})")
    op.execute(
        f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
        f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )
    op.execute(f"CREATE POLICY {table}_delete ON {table} FOR DELETE USING ({_PREDICATE})")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE follow_ups (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL,
            client_id UUID NOT NULL,
            checklist_id UUID,
            checklist_item_id UUID,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            channel TEXT NOT NULL DEFAULT 'EMAIL',
            status TEXT NOT NULL DEFAULT 'DRAFT',
            created_by UUID,
            approved_by UUID,
            approved_at TIMESTAMPTZ,
            sent_at TIMESTAMPTZ,
            delivered_at TIMESTAMPTZ,
            responded_at TIMESTAMPTZ,
            closed_at TIMESTAMPTZ,
            closed_by_document_id UUID,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_follow_ups_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_follow_ups_tenant_client
                FOREIGN KEY (tenant_id, client_id)
                REFERENCES clients (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_follow_ups_tenant_checklist
                FOREIGN KEY (tenant_id, checklist_id)
                REFERENCES client_checklists (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_follow_ups_tenant_checklist_item
                FOREIGN KEY (tenant_id, checklist_item_id)
                REFERENCES checklist_items (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_follow_ups_tenant_document
                FOREIGN KEY (tenant_id, closed_by_document_id)
                REFERENCES documents (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_follow_ups_status CHECK (
                status IN ('DRAFT', 'APPROVED', 'SENT', 'DELIVERED',
                           'RESPONDED', 'CLOSED', 'SEND_FAILED')
            ),
            CONSTRAINT ck_follow_ups_channel CHECK (channel IN ('EMAIL'))
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_follow_ups_client_status "
        "ON follow_ups (tenant_id, client_id, status, created_at)"
    )
    op.execute(
        """
        CREATE TABLE follow_up_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL,
            follow_up_id UUID NOT NULL,
            event_type TEXT NOT NULL,
            provider_message_id TEXT,
            payload JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_follow_up_events_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_follow_up_events_tenant_follow_up
                FOREIGN KEY (tenant_id, follow_up_id)
                REFERENCES follow_ups (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT ck_follow_up_events_type CHECK (
                event_type IN ('CREATED', 'APPROVED', 'SENT', 'DELIVERY_RECORDED',
                               'RESPONSE_RECORDED', 'CLOSED', 'SEND_FAILED')
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_follow_up_events_follow_up "
        "ON follow_up_events (tenant_id, follow_up_id, created_at)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_follow_up_events_provider_message "
        "ON follow_up_events (tenant_id, provider_message_id) "
        "WHERE provider_message_id IS NOT NULL"
    )
    _rls("follow_ups")
    _rls("follow_up_events")


def downgrade() -> None:
    for table in ("follow_up_events", "follow_ups"):
        op.execute(f"REVOKE ALL ON {table} FROM {APP_ROLE}")
        op.execute(f"DROP TABLE {table}")
