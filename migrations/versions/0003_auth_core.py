"""Authentication: hashed refresh tokens, sessions and login lookup

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10

Login happens before any user identity is known, so it cannot pass the
`users` RLS policy. Rather than widening that policy, authentication uses two
narrow SECURITY DEFINER functions owned by the migration role. They expose
exactly what the login and refresh flows need and nothing else.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"
_USER_PREDICATE = "user_id = nullif(current_setting('app.user_id', true), '')::uuid"


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")
    op.execute(
        "ALTER TABLE memberships ADD COLUMN manager_can_approve BOOLEAN NOT NULL DEFAULT false"
    )

    op.execute(
        """
        CREATE TABLE auth_sessions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_used_at TIMESTAMPTZ,
            revoked_at TIMESTAMPTZ,
            revoked_reason TEXT
        )
        """
    )
    op.execute("CREATE INDEX ix_auth_sessions_user_id ON auth_sessions (user_id)")

    op.execute(
        """
        CREATE TABLE auth_refresh_tokens (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            session_id UUID NOT NULL REFERENCES auth_sessions(id) ON DELETE CASCADE,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_hash TEXT NOT NULL,
            issued_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL,
            used_at TIMESTAMPTZ,
            revoked_at TIMESTAMPTZ,
            replaced_by_id UUID REFERENCES auth_refresh_tokens(id) ON DELETE SET NULL,
            CONSTRAINT uq_auth_refresh_tokens_token_hash UNIQUE (token_hash)
        )
        """
    )
    op.execute("CREATE INDEX ix_auth_refresh_tokens_session_id ON auth_refresh_tokens (session_id)")
    op.execute("CREATE INDEX ix_auth_refresh_tokens_user_id ON auth_refresh_tokens (user_id)")

    # Sessions and tokens are personal, not tenant-owned: they are scoped by
    # the authenticated user, never by a client-supplied tenant.
    for table in ("auth_sessions", "auth_refresh_tokens"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select ON {table} FOR SELECT USING ({_USER_PREDICATE})")
        op.execute(
            f"CREATE POLICY {table}_insert ON {table} FOR INSERT WITH CHECK ({_USER_PREDICATE})"
        )
        op.execute(
            f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
            f"USING ({_USER_PREDICATE}) WITH CHECK ({_USER_PREDICATE})"
        )
        op.execute(f"CREATE POLICY {table}_delete ON {table} FOR DELETE USING ({_USER_PREDICATE})")

    # Login lookup: returns the credential row for one email, bypassing RLS.
    op.execute(
        """
        CREATE FUNCTION app_login_lookup(p_email TEXT)
        RETURNS TABLE (id UUID, password_hash TEXT, is_active BOOLEAN)
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT u.id, u.password_hash, u.is_active
            FROM users u
            WHERE u.email = lower(p_email)
        $$
        """
    )

    # Refresh lookup: locks the presented token row for the duration of the
    # rotation transaction so concurrent refreshes serialise instead of racing.
    op.execute(
        """
        CREATE FUNCTION app_refresh_lookup(p_token_hash TEXT)
        RETURNS TABLE (
            id UUID,
            session_id UUID,
            user_id UUID,
            expires_at TIMESTAMPTZ,
            used_at TIMESTAMPTZ,
            revoked_at TIMESTAMPTZ,
            session_revoked_at TIMESTAMPTZ
        )
        LANGUAGE sql
        VOLATILE
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT t.id, t.session_id, t.user_id, t.expires_at,
                   t.used_at, t.revoked_at, s.revoked_at
            FROM auth_refresh_tokens t
            JOIN auth_sessions s ON s.id = t.session_id
            WHERE t.token_hash = p_token_hash
            FOR UPDATE OF t
        $$
        """
    )

    for function in ("app_login_lookup(TEXT)", "app_refresh_lookup(TEXT)"):
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO {APP_ROLE}")

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON auth_sessions TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON auth_refresh_tokens TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON auth_refresh_tokens FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON auth_sessions FROM {APP_ROLE}")
    op.execute("DROP FUNCTION IF EXISTS app_refresh_lookup(TEXT)")
    op.execute("DROP FUNCTION IF EXISTS app_login_lookup(TEXT)")

    for table in ("auth_refresh_tokens", "auth_sessions"):
        for policy in ("select", "insert", "update", "delete"):
            op.execute(f"DROP POLICY IF EXISTS {table}_{policy} ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    op.execute("DROP TABLE auth_refresh_tokens")
    op.execute("DROP TABLE auth_sessions")

    op.execute("ALTER TABLE memberships DROP COLUMN manager_can_approve")
    op.execute("ALTER TABLE users DROP COLUMN password_hash")
