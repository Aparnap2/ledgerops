"""Preserve the selected firm across refresh-token rotation

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-10

Found during T-0.10: ``refresh`` minted the new access token with
``tenant_id=None``, so every access-token expiry silently dropped the firm
context and tenant-scoped endpoints answered TENANT_REQUIRED until the client
re-selected a firm. The selected tenant is now recorded on the session at
selection time and carried into refreshed tokens. Membership is still
re-resolved from the database on every request, so a revoked membership
continues to fail closed regardless of this claim.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "ledgerops_app"

_REFRESH_LOOKUP_V2 = """
CREATE FUNCTION app_refresh_lookup(p_token_hash TEXT)
RETURNS TABLE (
    id UUID,
    session_id UUID,
    user_id UUID,
    expires_at TIMESTAMPTZ,
    used_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    session_revoked_at TIMESTAMPTZ,
    tenant_id UUID
)
LANGUAGE sql
VOLATILE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT t.id, t.session_id, t.user_id, t.expires_at,
           t.used_at, t.revoked_at, s.revoked_at, s.tenant_id
    FROM auth_refresh_tokens t
    JOIN auth_sessions s ON s.id = t.session_id
    WHERE t.token_hash = p_token_hash
    FOR UPDATE OF t
$$
"""

_REFRESH_LOOKUP_V1 = """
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


def _replace_refresh_lookup(body: str) -> None:
    op.execute("DROP FUNCTION IF EXISTS app_refresh_lookup(TEXT)")
    op.execute(body)
    op.execute("REVOKE ALL ON FUNCTION app_refresh_lookup(TEXT) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION app_refresh_lookup(TEXT) TO {APP_ROLE}")


def upgrade() -> None:
    op.execute(
        "ALTER TABLE auth_sessions "
        "ADD COLUMN tenant_id UUID REFERENCES tenants(id) ON DELETE SET NULL"
    )
    _replace_refresh_lookup(_REFRESH_LOOKUP_V2)


def downgrade() -> None:
    _replace_refresh_lookup(_REFRESH_LOOKUP_V1)
    op.execute("ALTER TABLE auth_sessions DROP COLUMN tenant_id")
