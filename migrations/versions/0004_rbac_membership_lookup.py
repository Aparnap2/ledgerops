"""RBAC: membership-scoped tenant visibility and role/status domain checks

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10

Listing "my firms" needs to read tenants before a tenant is selected. Rather
than a SECURITY DEFINER function, the tenants SELECT policy is widened by
exactly one condition: a tenant is visible if the caller holds a membership in
it. That is still fail-closed — no context and no membership yields no rows.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = (
    "OWNER",
    "ADMIN",
    "OPERATIONS_MANAGER",
    "SENIOR_ACCOUNTANT",
    "BOOKKEEPER",
    "CLIENT_COORDINATOR",
    "CLIENT_USER",
    "AUDITOR",
)
STATUSES = ("ACTIVE", "INVITED", "SUSPENDED", "REVOKED")

_ROLE_LIST = ", ".join(f"'{role}'" for role in ROLES)
_STATUS_LIST = ", ".join(f"'{status}'" for status in STATUSES)


def upgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenants_isolation ON tenants")
    op.execute(
        """
        CREATE POLICY tenants_select ON tenants FOR SELECT USING (
            id = nullif(current_setting('app.tenant_id', true), '')::uuid
            OR EXISTS (
                SELECT 1 FROM memberships m
                WHERE m.tenant_id = tenants.id
                  AND m.user_id = nullif(current_setting('app.user_id', true), '')::uuid
            )
        )
        """
    )

    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_memberships_user_tenant ON memberships (user_id, tenant_id)"
    )

    op.execute(
        f"ALTER TABLE memberships ADD CONSTRAINT ck_memberships_role CHECK (role IN ({_ROLE_LIST}))"
    )
    op.execute(
        f"ALTER TABLE memberships ADD CONSTRAINT ck_memberships_status "
        f"CHECK (status IN ({_STATUS_LIST}))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE memberships DROP CONSTRAINT IF EXISTS ck_memberships_status")
    op.execute("ALTER TABLE memberships DROP CONSTRAINT IF EXISTS ck_memberships_role")
    op.execute("DROP INDEX IF EXISTS ix_memberships_user_tenant")

    op.execute("DROP POLICY IF EXISTS tenants_select ON tenants")
    op.execute(
        "CREATE POLICY tenants_isolation ON tenants FOR SELECT "
        "USING (id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
    )
