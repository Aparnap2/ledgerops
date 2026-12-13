"""Integration connections and notification receipts

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-10

Tenant ownership authority for external events is the tenant-owned
*connection* row. Webhook payloads never supply tenant identity: the
notification endpoint resolves the connection (SECURITY DEFINER lookup by
external mailbox id) and authenticates it with its per-connection secret
(held as a SHA-256 hash). Notifications are persisted as receipts and
deduplicated before acknowledgement; workers fetch content afterwards.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE integration_connections (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            provider TEXT NOT NULL,
            external_mailbox_id TEXT NOT NULL,
            display_name TEXT,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            history_cursor TEXT,
            watch_expires_at TIMESTAMPTZ,
            webhook_secret_hash TEXT,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_integration_connections_provider
                CHECK (provider IN ('GMAIL', 'MICROSOFT365', 'IMAP')),
            CONSTRAINT ck_integration_connections_status
                CHECK (status IN ('ACTIVE', 'PAUSED', 'EXPIRED', 'REVOKED')),
            CONSTRAINT uq_integration_connections_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_integration_connections_provider_mailbox
                UNIQUE (provider, external_mailbox_id)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE integration_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            connection_id UUID NOT NULL,
            provider_event_id TEXT NOT NULL,
            provider_message_id TEXT NOT NULL,
            event_kind TEXT NOT NULL DEFAULT 'MESSAGE_CHANGED',
            status TEXT NOT NULL DEFAULT 'RECEIVED',
            document_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_integration_events_status
                CHECK (status IN ('RECEIVED', 'PROCESSING', 'COMPLETED', 'FAILED')),
            CONSTRAINT uq_integration_events_connection_event
                UNIQUE (connection_id, provider_event_id),
            CONSTRAINT fv_integration_events_tenant_connection
                FOREIGN KEY (tenant_id, connection_id)
                REFERENCES integration_connections (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_integration_events_message "
        "ON integration_events (connection_id, provider_message_id)"
    )
    op.execute(
        "CREATE INDEX idx_integration_events_tenant_created "
        "ON integration_events (tenant_id, created_at)"
    )

    for table in ("integration_connections", "integration_events"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select ON {table} FOR SELECT USING ({_PREDICATE})")
        op.execute(f"CREATE POLICY {table}_insert ON {table} FOR INSERT WITH CHECK ({_PREDICATE})")
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
            f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
        )
        if table == "integration_events":
            op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO {APP_ROLE}")
        else:
            # Connections are provisioned by owner tooling, read by the API.
            op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION app_resolve_connection(p_connection_id UUID)
        RETURNS TABLE (
            id UUID,
            tenant_id UUID,
            status TEXT,
            webhook_secret_hash TEXT,
            history_cursor TEXT,
            watch_expires_at TIMESTAMPTZ
        )
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT c.id, c.tenant_id, c.status, c.webhook_secret_hash,
                   c.history_cursor, c.watch_expires_at
            FROM integration_connections c
            WHERE c.id = p_connection_id
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION app_resolve_connection(UUID) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION app_resolve_connection(UUID) TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS app_resolve_connection(UUID)")
    op.execute(f"REVOKE ALL ON integration_events FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON integration_connections FROM {APP_ROLE}")
    op.execute("DROP TABLE integration_events")
    op.execute("DROP TABLE integration_connections")
