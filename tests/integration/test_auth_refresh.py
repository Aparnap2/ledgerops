"""Refresh rotation under real concurrency and pooled-connection hygiene."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine
from tests.support import app_async_url

from backend.application.services import auth as auth_service
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine
from backend.infrastructure.database.session import session_factory

pytestmark = pytest.mark.integration


@pytest.fixture()
async def settings(test_database_url: URL) -> AsyncIterator[Settings]:
    resolved = get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False)
        }
    )
    configure_engine(resolved.database_url)
    try:
        yield resolved
    finally:
        await dispose_engine()


async def _login(settings: Settings, seeded_user: dict[str, str]) -> auth_service.LoginResult:
    async with session_factory()() as session, session.begin():
        return await auth_service.login(
            session,
            settings,
            email=seeded_user["email"],
            password=seeded_user["password"],
        )


async def test_concurrent_refresh_yields_exactly_one_winner(
    settings: Settings, seeded_user: dict[str, str]
) -> None:
    login = await _login(settings, seeded_user)

    async def attempt() -> object:
        async with session_factory()() as session, session.begin():
            return await auth_service.refresh(
                session, settings, presented_token=login.refresh_token
            )

    results = await asyncio.gather(attempt(), attempt(), return_exceptions=True)

    winners = [r for r in results if isinstance(r, auth_service.RefreshResult)]
    losers = [r for r in results if isinstance(r, auth_service.AuthError)]

    assert len(winners) == 1, results
    assert len(losers) == 1, results
    assert losers[0].code == "REFRESH_IN_PROGRESS"
    assert losers[0].status_code == 409

    # The winning session is intact and still rotatable.
    async with session_factory()() as session, session.begin():
        rotated = await auth_service.refresh(
            session, settings, presented_token=winners[0].refresh_token
        )
    assert rotated.refresh_token != winners[0].refresh_token


async def test_pooled_connection_does_not_carry_tenant_context(
    test_database_url: URL, seeded_tenants: dict[str, str]
) -> None:
    engine = create_async_engine(
        app_async_url(test_database_url).render_as_string(hide_password=False),
        pool_size=1,
        max_overflow=0,
    )
    try:
        async with engine.connect() as conn, conn.begin():
            await conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"),
                {"t": seeded_tenants["tenant_a"]},
            )
            inside = (await conn.execute(text("SELECT count(*) FROM clients"))).scalar_one()
            assert inside == 1

        # Same physical connection, new transaction, no context set.
        async with engine.connect() as conn:
            after = (await conn.execute(text("SELECT count(*) FROM clients"))).scalar_one()
            assert after == 0
    finally:
        await engine.dispose()
