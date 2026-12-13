"""Async database engine and connectivity probe."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from backend.infrastructure.config import get_settings

_engine: AsyncEngine | None = None


def configure_engine(url: str | None = None) -> AsyncEngine:
    """Create (or replace) the process engine. Tests point it at their own database."""
    global _engine
    if _engine is not None:
        raise RuntimeError("engine already configured; dispose it first")
    _engine = create_async_engine(url or get_settings().database_url, pool_pre_ping=True)
    return _engine


def get_engine() -> AsyncEngine:
    return _engine if _engine is not None else configure_engine()


async def check_database() -> None:
    async with get_engine().connect() as connection:
        await connection.execute(text("SELECT 1"))


async def dispose_engine() -> None:
    global _engine
    if _engine is not None:
        await _engine.dispose()
        _engine = None
