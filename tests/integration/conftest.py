"""Integration harness: real PostgreSQL, migrations applied, isolated schema."""

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine, make_url

from backend.infrastructure.config import get_settings

TEST_DB = "ledgerops_test"


def _admin_url(database: str = "postgres") -> URL:
    return make_url(get_settings().database_url_sync).set(
        drivername="postgresql", database=database
    )


def _create_database(name: str) -> None:
    with psycopg.connect(
        _admin_url().render_as_string(hide_password=False), autocommit=True
    ) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists is None:
            conn.execute(f'CREATE DATABASE "{name}"')


def _drop_database(name: str) -> None:
    with psycopg.connect(
        _admin_url().render_as_string(hide_password=False), autocommit=True
    ) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _alembic_config(url: URL) -> Config:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False))
    return config


@pytest.fixture(scope="session")
def test_database_url() -> URL:
    _create_database(TEST_DB)
    return make_url(get_settings().database_url_sync).set(database=TEST_DB)


@pytest.fixture(scope="session")
def migrated_database(test_database_url: URL) -> Config:
    config = _alembic_config(test_database_url)
    command.upgrade(config, "head")
    return config


@pytest.fixture()
def db_connection(migrated_database: Config, test_database_url: URL) -> Iterator[Any]:
    engine: Engine = create_engine(test_database_url)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()
    engine.dispose()


@pytest.fixture()
def roundtrip_database() -> Iterator[URL]:
    name = f"ledgerops_rt_{uuid.uuid4().hex[:12]}"
    _create_database(name)
    url = make_url(get_settings().database_url_sync).set(database=name)
    try:
        yield url
    finally:
        _drop_database(name)
