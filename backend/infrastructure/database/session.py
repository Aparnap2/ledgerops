"""Async session factory and transaction-scoped tenant/user context."""

from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.infrastructure.database.engine import get_engine


def session_factory() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """One transaction per request.

    Committed on success, rolled back on any exception. A handler may commit
    early and then raise (for example to persist a security revocation that
    must survive the error response); the final rollback is then a no-op.
    """
    async with session_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def set_tenant_context(session: AsyncSession, tenant_id: UUID) -> None:
    """Scope the current transaction to one tenant. Never accept this from a client."""
    await session.execute(
        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )


async def set_user_context(session: AsyncSession, user_id: UUID) -> None:
    """Allow an authenticated user to resolve their own memberships before tenant selection."""
    await session.execute(
        text("SELECT set_config('app.user_id', :user_id, true)"),
        {"user_id": str(user_id)},
    )


async def clear_context(session: AsyncSession) -> None:
    """Drop the tenant/user context (defence in depth on pooled connections)."""
    await session.execute(
        text("SELECT set_config('app.tenant_id', '', true), set_config('app.user_id', '', true)")
    )
