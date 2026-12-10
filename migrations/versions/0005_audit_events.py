"""Append-only audit trail with tenant isolation

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10

Two deviations from the spec DDL, both deliberate:

- ``correlation_id`` is TEXT, not UUID, because a caller may supply an
  arbitrary correlation id and truncating or rejecting it would lose the link
  to the caller's logs.
- ``request_id`` is added so a user-visible error can be traced to the exact
  audit row.

Immutability is enforced twice: the application role holds no UPDATE/DELETE
grant, and a trigger rejects both operations for anyone but the migration
owner (the only role allowed to purge during a controlled retention job).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE audit_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            actor_type TEXT NOT NULL,
            actor_id UUID REFERENCES users(id) ON DELETE SET NULL,
            action TEXT NOT NULL,
            resource_type TEXT NOT NULL,
            resource_id UUID NOT NULL,
            before_data JSONB,
            after_data JSONB,
            request_id TEXT,
            correlation_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_audit_events_actor_type
                CHECK (actor_type IN ('USER', 'SYSTEM', 'SERVICE')),
            CONSTRAINT ck_audit_events_actor_identity
                CHECK (actor_type <> 'USER' OR actor_id IS NOT NULL)
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_audit_resource "
        "ON audit_events (tenant_id, resource_type, resource_id, created_at)"
    )
    op.execute("CREATE INDEX idx_audit_tenant_created ON audit_events (tenant_id, created_at)")

    op.execute("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY")
    predicate = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
    op.execute(f"CREATE POLICY audit_events_select ON audit_events FOR SELECT USING ({predicate})")
    op.execute(
        f"CREATE POLICY audit_events_insert ON audit_events FOR INSERT WITH CHECK ({predicate})"
    )
    # No UPDATE or DELETE policy: those paths do not exist for the app role.
    op.execute(f"GRANT SELECT, INSERT ON audit_events TO {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION audit_events_reject_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF current_user <> 'ledgerops_owner' THEN
                RAISE EXCEPTION 'audit_events is append-only (attempted %)', TG_OP
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER audit_events_no_update_delete "
        "BEFORE UPDATE OR DELETE ON audit_events "
        "FOR EACH ROW EXECUTE FUNCTION audit_events_reject_mutation()"
    )
    op.execute(
        "CREATE TRIGGER audit_events_no_truncate "
        "BEFORE TRUNCATE ON audit_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION audit_events_reject_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_events_no_truncate ON audit_events")
    op.execute("DROP TRIGGER IF EXISTS audit_events_no_update_delete ON audit_events")
    op.execute("DROP FUNCTION IF EXISTS audit_events_reject_mutation()")
    op.execute(f"REVOKE ALL ON audit_events FROM {APP_ROLE}")
    op.execute("DROP TABLE audit_events")
