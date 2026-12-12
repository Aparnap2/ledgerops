"""Harden bootstrap: no blanket INSERT for the application role

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-10

Gate A finding: ``tenants_bootstrap`` and ``users_bootstrap`` granted
``INSERT ... WITH CHECK (true)`` to the application role, so any code path (or
injection) could mint firms and identities with no validation.

They are replaced by two narrower mechanisms:

* Firm creation moves to an owner-privileged provisioning CLI, which does not
  use the application role at all.
* Inviting a user goes through ``app_invite_user``: a SECURITY DEFINER
  function that validates and normalises the email and can only touch the
  ``users`` table.

The application role keeps SELECT/UPDATE (RLS-scoped) but loses INSERT on both
tables. Owner-based tests and fixtures are unaffected because they connect as
the migration owner.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"


def upgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenants_bootstrap ON tenants")
    op.execute("DROP POLICY IF EXISTS users_bootstrap ON users")

    op.execute(f"REVOKE INSERT ON tenants FROM {APP_ROLE}")
    op.execute(f"REVOKE INSERT ON users FROM {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION app_invite_user(p_email TEXT, p_full_name TEXT)
        RETURNS UUID
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
        DECLARE
            v_email TEXT := lower(btrim(coalesce(p_email, '')));
            v_name  TEXT := btrim(coalesce(p_full_name, ''));
            v_id    UUID;
        BEGIN
            IF v_email = '' OR position('@' IN v_email) = 0 THEN
                RAISE EXCEPTION 'invalid email address'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF v_name = '' THEN
                RAISE EXCEPTION 'full name is required'
                    USING ERRCODE = 'check_violation';
            END IF;

            INSERT INTO users (email, full_name)
            VALUES (v_email, v_name)
            ON CONFLICT (email) DO NOTHING;

            SELECT id INTO v_id FROM users WHERE email = v_email;
            RETURN v_id;
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION app_invite_user(TEXT, TEXT) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION app_invite_user(TEXT, TEXT) TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS app_invite_user(TEXT, TEXT)")

    op.execute(f"GRANT INSERT ON users TO {APP_ROLE}")
    op.execute(f"GRANT INSERT ON tenants TO {APP_ROLE}")
    op.execute("CREATE POLICY users_bootstrap ON users FOR INSERT WITH CHECK (true)")
    op.execute("CREATE POLICY tenants_bootstrap ON tenants FOR INSERT WITH CHECK (true)")
