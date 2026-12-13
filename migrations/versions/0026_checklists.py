"""Checklists (T-4.6, FR-013)

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-11

Configurable per-client document checklists (spec §8): reusable templates
with items, per-client/per-period instances, item statuses, and evidence
links to documents. Tenant-composite foreign keys make cross-tenant
references impossible; RLS scopes the application role.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
_TABLES = (
    "checklist_templates",
    "checklist_template_items",
    "client_checklists",
    "checklist_items",
    "checklist_evidence",
)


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
        CREATE TABLE checklist_templates (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            name TEXT NOT NULL,
            description TEXT,
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_checklist_templates_tenant_id UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE checklist_template_items (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL,
            template_id UUID NOT NULL,
            name TEXT NOT NULL,
            document_types JSONB NOT NULL DEFAULT '[]'::jsonb,
            required BOOLEAN NOT NULL DEFAULT TRUE,
            condition TEXT,
            sequence INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_checklist_template_items_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_checklist_template_items_tenant_template
                FOREIGN KEY (tenant_id, template_id)
                REFERENCES checklist_templates (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_checklist_template_items_template "
        "ON checklist_template_items (tenant_id, template_id, sequence)"
    )
    op.execute(
        """
        CREATE TABLE client_checklists (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL,
            client_id UUID NOT NULL,
            period_id UUID,
            template_id UUID NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_client_checklists_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT fv_client_checklists_tenant_client
                FOREIGN KEY (tenant_id, client_id)
                REFERENCES clients (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_client_checklists_tenant_period
                FOREIGN KEY (tenant_id, period_id)
                REFERENCES accounting_periods (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_client_checklists_tenant_template
                FOREIGN KEY (tenant_id, template_id)
                REFERENCES checklist_templates (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_client_checklists_client "
        "ON client_checklists (tenant_id, client_id, created_at)"
    )
    op.execute(
        """
        CREATE TABLE checklist_items (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL,
            checklist_id UUID NOT NULL,
            template_item_id UUID NOT NULL,
            status TEXT NOT NULL DEFAULT 'NOT_REQUESTED',
            reviewed_by UUID,
            reviewed_at TIMESTAMPTZ,
            waived_reason TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_checklist_items_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_checklist_items_checklist_template_item
                UNIQUE (tenant_id, checklist_id, template_item_id),
            CONSTRAINT fv_checklist_items_tenant_checklist
                FOREIGN KEY (tenant_id, checklist_id)
                REFERENCES client_checklists (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_checklist_items_tenant_template_item
                FOREIGN KEY (tenant_id, template_item_id)
                REFERENCES checklist_template_items (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT ck_checklist_items_status CHECK (
                status IN ('NOT_REQUESTED', 'REQUESTED', 'RECEIVED', 'UNDER_REVIEW',
                           'ACCEPTED', 'REJECTED', 'WAIVED')
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_checklist_items_checklist "
        "ON checklist_items (tenant_id, checklist_id, status)"
    )
    op.execute(
        """
        CREATE TABLE checklist_evidence (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id UUID NOT NULL,
            checklist_item_id UUID NOT NULL,
            document_id UUID NOT NULL,
            linked_by UUID,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_checklist_evidence_tenant_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_checklist_evidence_item_document
                UNIQUE (tenant_id, checklist_item_id, document_id),
            CONSTRAINT fv_checklist_evidence_tenant_item
                FOREIGN KEY (tenant_id, checklist_item_id)
                REFERENCES checklist_items (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fv_checklist_evidence_tenant_document
                FOREIGN KEY (tenant_id, document_id)
                REFERENCES documents (tenant_id, id) ON DELETE CASCADE
        )
        """
    )
    for table in _TABLES:
        _rls(table)


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"REVOKE ALL ON {table} FROM {APP_ROLE}")
        op.execute(f"DROP TABLE {table}")
