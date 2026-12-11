"""Shared pytest fixtures for LedgerOps."""

import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from psycopg import connect, sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine, make_url

from apps.api.main import create_app
from backend.application.security.passwords import hash_password
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine
from tests.support import (
    TEST_DB,
    admin_url,
    alembic_config,
    app_async_url,
    create_database,
    drop_database,
)


@pytest.fixture(autouse=True)
def _scrub_ai_provider_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Pin the stub provider for tests unless a test opts in explicitly.

    A developer ``.env`` selecting OpenRouter (with a real key) must never
    leak into the suite: force ``AI_PROVIDER=stub``, drop any
    ``OPENROUTER_API_KEY``, and bust the cached settings around each test.
    """
    monkeypatch.setenv("AI_PROVIDER", "stub")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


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
            text("DELETE FROM audit_events WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
        conn.execute(
            text("DELETE FROM document_versions WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
        conn.execute(
            text("DELETE FROM documents WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
        conn.execute(
            text("DELETE FROM accounting_periods WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
        conn.execute(
            text("DELETE FROM clients WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
        conn.execute(
            text("DELETE FROM idempotency_keys WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
        conn.execute(
            text("DELETE FROM outbox_events WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
        conn.execute(
            text("DELETE FROM processed_events WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
        )
        conn.execute(
            text("DELETE FROM integration_connections WHERE tenant_id = ANY(:ids)"),
            {"ids": [ids["tenant_a"], ids["tenant_b"]]},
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


@pytest.fixture()
def seeded_user(migrated_database: Config, test_database_url: URL) -> Iterator[dict[str, str]]:
    """One firm, one active owner with a known password, one client."""
    password = "correct horse battery staple"
    ids = {
        "tenant": str(uuid.uuid4()),
        "user": str(uuid.uuid4()),
        "client": str(uuid.uuid4()),
        "email": f"owner-{uuid.uuid4().hex[:8]}@example.com",
        "password": password,
    }
    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": ids["tenant"], "name": "Firm", "slug": f"firm-{ids['tenant'][:8]}"},
        )
        conn.execute(
            text(
                "INSERT INTO users (id, email, full_name, password_hash) "
                "VALUES (:id, :email, :name, :hash)"
            ),
            {
                "id": ids["user"],
                "email": ids["email"],
                "name": "Owner",
                "hash": hash_password(password),
            },
        )
        conn.execute(
            text(
                "INSERT INTO memberships (tenant_id, user_id, role) "
                "VALUES (:tenant, :user, 'OWNER')"
            ),
            {"tenant": ids["tenant"], "user": ids["user"]},
        )
        conn.execute(
            text("INSERT INTO clients (id, tenant_id, legal_name) VALUES (:id, :t, :name)"),
            {"id": ids["client"], "t": ids["tenant"], "name": "Acme"},
        )
    yield ids
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_events WHERE tenant_id = :t"), {"t": ids["tenant"]})
        conn.execute(
            text("DELETE FROM document_versions WHERE tenant_id = :t"), {"t": ids["tenant"]}
        )
        conn.execute(text("DELETE FROM documents WHERE tenant_id = :t"), {"t": ids["tenant"]})
        conn.execute(
            text("DELETE FROM accounting_periods WHERE tenant_id = :t"), {"t": ids["tenant"]}
        )
        conn.execute(text("DELETE FROM clients WHERE tenant_id = :t"), {"t": ids["tenant"]})
        conn.execute(
            text("DELETE FROM idempotency_keys WHERE tenant_id = :t"), {"t": ids["tenant"]}
        )
        conn.execute(text("DELETE FROM outbox_events WHERE tenant_id = :t"), {"t": ids["tenant"]})
        conn.execute(
            text("DELETE FROM processed_events WHERE tenant_id = :t"), {"t": ids["tenant"]}
        )
        conn.execute(
            text("DELETE FROM integration_connections WHERE tenant_id = :t"), {"t": ids["tenant"]}
        )
        conn.execute(text("DELETE FROM memberships WHERE tenant_id = :t"), {"t": ids["tenant"]})
        conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": ids["user"]})
        conn.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": ids["tenant"]})
    engine.dispose()


@pytest.fixture()
async def app_settings(test_database_url: URL) -> AsyncIterator[Settings]:
    """Settings pointed at the test database through the application role."""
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


@pytest.fixture()
async def api_client(test_database_url: URL) -> AsyncIterator[AsyncClient]:
    """API wired to the test database through the least-privilege role."""
    settings = get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False)
        }
    )
    configure_engine(settings.database_url)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.local"
        ) as client:
            yield client
    finally:
        await dispose_engine()


__all__ = [
    "api_client",
    "app_settings",
    "db_connection",
    "migrated_database",
    "seeded_tenants",
    "seeded_user",
    "test_database_url",
]
