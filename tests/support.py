"""Shared integration helpers (database creation, alembic config)."""

from alembic.config import Config
from psycopg import connect
from sqlalchemy.engine import URL, make_url

from backend.infrastructure.config import get_settings

TEST_DB = "ledgerops_test"


def admin_url(database: str = "postgres") -> URL:
    return make_url(get_settings().database_url_sync).set(
        drivername="postgresql", database=database
    )


def create_database(name: str) -> None:
    with connect(admin_url().render_as_string(hide_password=False), autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists is None:
            conn.execute(f'CREATE DATABASE "{name}"')


def drop_database(name: str) -> None:
    with connect(admin_url().render_as_string(hide_password=False), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def alembic_config(url: URL) -> Config:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False))
    return config


def app_async_url(base: URL) -> URL:
    """Same database, connected as the least-privilege application role."""
    settings = get_settings()
    return base.set(
        username=settings.app_database_user,
        password=settings.app_database_password.get_secret_value(),
        drivername="postgresql+asyncpg",
    )


def app_engine_url(base: URL) -> URL:
    settings = get_settings()
    return base.set(
        username=settings.app_database_user,
        password=settings.app_database_password.get_secret_value(),
        drivername="postgresql+psycopg",
    )
