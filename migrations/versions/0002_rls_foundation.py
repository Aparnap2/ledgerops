"""Tenant isolation with row-level security and a least-privilege app role

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"

_TENANT_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
_USER_PREDICATE = "user_id = nullif(current_setting('app.user_id', true), '')::uuid"
_TENANT_SELF = "id = nullif(current_setting('app.tenant_id', true), '')::uuid"

_USER_VISIBLE = (
    "users.id = nullif(current_setting('app.user_id', true), '')::uuid "
    "OR EXISTS ("
    "SELECT 1 FROM memberships m "
    "WHERE m.user_id = users.id "
    "AND m.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
    ")"
)


def upgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
            CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
          END IF;
        END
        $$;
        """
    )

    # Tenants: readable only in their own context; a new firm is a bootstrap write.
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenants_isolation ON tenants FOR SELECT USING ({_TENANT_SELF})")
    op.execute("CREATE POLICY tenants_bootstrap ON tenants FOR INSERT WITH CHECK (true)")
    op.execute(
        f"CREATE POLICY tenants_update ON tenants FOR UPDATE USING ({_TENANT_SELF}) "
        f"WITH CHECK ({_TENANT_SELF})"
    )

    # Users are global identities, but only visible to themselves or a shared tenant.
    op.execute("ALTER TABLE users ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY users_isolation ON users FOR SELECT USING ({_USER_VISIBLE})")
    op.execute("CREATE POLICY users_bootstrap ON users FOR INSERT WITH CHECK (true)")
    op.execute(
        f"CREATE POLICY users_update ON users FOR UPDATE USING ({_USER_VISIBLE}) "
        f"WITH CHECK ({_USER_VISIBLE})"
    )

    # Memberships: readable by the user for login, writable only in tenant context.
    op.execute("ALTER TABLE memberships ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY memberships_select ON memberships FOR SELECT "
        f"USING ({_TENANT_PREDICATE} OR {_USER_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY memberships_insert ON memberships FOR INSERT "
        f"WITH CHECK ({_TENANT_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY memberships_update ON memberships FOR UPDATE "
        f"USING ({_TENANT_PREDICATE}) WITH CHECK ({_TENANT_PREDICATE})"
    )
    op.execute(
        f"CREATE POLICY memberships_delete ON memberships FOR DELETE USING ({_TENANT_PREDICATE})"
    )

    for table in ("clients", "accounting_periods"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_select ON {table} FOR SELECT USING ({_TENANT_PREDICATE})"
        )
        op.execute(
            f"CREATE POLICY {table}_insert ON {table} FOR INSERT WITH CHECK ({_TENANT_PREDICATE})"
        )
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
            f"USING ({_TENANT_PREDICATE}) WITH CHECK ({_TENANT_PREDICATE})"
        )
        op.execute(
            f"CREATE POLICY {table}_delete ON {table} FOR DELETE USING ({_TENANT_PREDICATE})"
        )

    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON tenants TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON users TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON memberships TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON clients TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON accounting_periods TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON accounting_periods FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON clients FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON memberships FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON users FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON tenants FROM {APP_ROLE}")
    op.execute("REVOKE USAGE ON SCHEMA public FROM ledgerops_app")

    for table in ("accounting_periods", "clients", "memberships", "users", "tenants"):
        for policy in (
            f"{table}_isolation",
            f"{table}_select",
            f"{table}_bootstrap",
            f"{table}_insert",
            f"{table}_update",
            f"{table}_delete",
        ):
            op.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
