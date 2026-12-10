"""Shared pytest fixtures for LedgerOps."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from psycopg import connect, sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine, make_url

from backend.infrastructure.config import get_settings
from tests.support import (
    TEST_DB,
    admin_url,
    alembic_config,
    create_database,
    drop_database,
)


@pytest.fixture(scope="session")
def test_database_url() -> URL:
    create_database(TEST_DB)
    return make_url(get_settings().database_url_sync).set(database=TEST_DB)


@pytest.fixture(scope="session")
def migrated_database(test_database_url: URL) -> Config:
    config = alembic_config(test_database_url)
    command.upgrade(config, "head")
    return config


@pytest.fixture(scope="session", autouse=True)
def app_role_login(migrated_database: Config) -> None:
    """Activate the NOLOGIN application role with the configured password."""
    settings = get_settings()
    with connect(admin_url().render_as_string(hide_password=False), autocommit=True) as conn:
        conn.execute(
            sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                sql.Identifier(settings.app_database_user),
                sql.Literal(settings.app_database_password.get_secret_value()),
            )
        )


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
    create_database(name)
    url = make_url(get_settings().database_url_sync).set(database=name)
    try:
        yield url
    finally:
        drop_database(name)


@pytest.fixture()
def seeded_tenants(migrated_database: Config, test_database_url: URL) -> Iterator[dict[str, str]]:
    """Two tenants, one user and one client each, committed for app-role tests."""
    ids = {
        "tenant_a": str(uuid.uuid4()),
        "tenant_b": str(uuid.uuid4()),
        "user_a": str(uuid.uuid4()),
        "user_b": str(uuid.uuid4()),
        "client_a": str(uuid.uuid4()),
        "client_b": str(uuid.uuid4()),
    }
    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:id, :name, :slug)"),
            [
                {"id": ids["tenant_a"], "name": "Tenant A", "slug": f"a-{ids['tenant_a'][:8]}"},
                {"id": ids["tenant_b"], "name": "Tenant B", "slug": f"b-{ids['tenant_b'][:8]}"},
            ],
        )
        conn.execute(
            text("INSERT INTO users (id, email, full_name) VALUES (:id, :email, :name)"),
            [
                {"id": ids["user_a"], "email": f"a-{ids['user_a'][:8]}@example.com", "name": "A"},
                {"id": ids["user_b"], "email": f"b-{ids['user_b'][:8]}@example.com", "name": "B"},
            ],
        )
        conn.execute(
            text(
                "INSERT INTO memberships (tenant_id, user_id, role) "
                "VALUES (:tenant_id, :user_id, 'OWNER')"
            ),
            [
                {"tenant_id": ids["tenant_a"], "user_id": ids["user_a"]},
                {"tenant_id": ids["tenant_b"], "user_id": ids["user_b"]},
            ],
        )
        conn.execute(
            text("INSERT INTO clients (id, tenant_id, legal_name) VALUES (:id, :t, :name)"),
            [
                {"id": ids["client_a"], "t": ids["tenant_a"], "name": "Client A"},
                {"id": ids["client_b"], "t": ids["tenant_b"], "name": "Client B"},
            ],
        )
    yield ids
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM clients WHERE id = ANY(:ids)"),
            {"ids": [ids["client_a"], ids["client_b"]]},
        )
        conn.execute(
            text("DELETE FROM memberships WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
        conn.execute(
            text("DELETE FROM users WHERE id = ANY(:ids)"), {"ids": [ids["user_a"], ids["user_b"]]}
        )
        conn.execute(
            text("DELETE FROM tenants WHERE id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
    engine.dispose()


__all__ = ["db_connection", "migrated_database", "seeded_tenants", "test_database_url"]
