"""Database-level tenant isolation and least-privilege checks."""

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import DBAPIError
from tests.support import app_engine_url

pytestmark = pytest.mark.security


@pytest.fixture()
def app_engine(test_database_url: URL) -> Iterator[Engine]:
    engine = create_engine(app_engine_url(test_database_url))
    yield engine
    engine.dispose()


def _set_context(conn: object, key: str, value: str) -> None:
    conn.execute(  # type: ignore[attr-defined]
        text(f"SELECT set_config('{key}', :value, true)"),
        {"value": value},
    )


def test_app_role_sees_only_its_own_tenant(
    app_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with app_engine.connect() as conn, conn.begin():
        _set_context(conn, "app.tenant_id", seeded_tenants["tenant_a"])
        client_ids = [str(row) for row in conn.execute(text("SELECT id FROM clients")).scalars()]
        tenant_ids = [str(row) for row in conn.execute(text("SELECT id FROM tenants")).scalars()]

    assert client_ids == [seeded_tenants["client_a"]]
    assert tenant_ids == [seeded_tenants["tenant_a"]]


def test_no_tenant_context_returns_no_rows(
    app_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with app_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM clients")).scalar_one() == 0
        assert conn.execute(text("SELECT count(*) FROM tenants")).scalar_one() == 0
        assert conn.execute(text("SELECT count(*) FROM memberships")).scalar_one() == 0


def test_cross_tenant_insert_is_rejected(
    app_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with pytest.raises(DBAPIError), app_engine.begin() as conn:
        _set_context(conn, "app.tenant_id", seeded_tenants["tenant_a"])
        conn.execute(
            text(
                "INSERT INTO clients (id, tenant_id, legal_name) "
                "VALUES (gen_random_uuid(), :tenant_id, 'Smuggled')"
            ),
            {"tenant_id": seeded_tenants["tenant_b"]},
        )


def test_cross_tenant_update_and_delete_touch_no_rows(
    app_engine: Engine, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    with app_engine.begin() as conn:
        _set_context(conn, "app.tenant_id", seeded_tenants["tenant_a"])
        updated = conn.execute(
            text("UPDATE clients SET legal_name = 'hijacked' WHERE id = :id"),
            {"id": seeded_tenants["client_b"]},
        )
        deleted = conn.execute(
            text("DELETE FROM clients WHERE id = :id"),
            {"id": seeded_tenants["client_b"]},
        )

    assert updated.rowcount == 0
    assert deleted.rowcount == 0

    owner_engine = create_engine(test_database_url)
    with owner_engine.connect() as conn:
        name = conn.execute(
            text("SELECT legal_name FROM clients WHERE id = :id"),
            {"id": seeded_tenants["client_b"]},
        ).scalar_one()
    owner_engine.dispose()
    assert name == "Client B"


def test_user_context_resolves_own_memberships(
    app_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with app_engine.connect() as conn, conn.begin():
        _set_context(conn, "app.user_id", seeded_tenants["user_a"])
        tenant_ids = [
            str(row) for row in conn.execute(text("SELECT tenant_id FROM memberships")).scalars()
        ]
        user_ids = [str(row) for row in conn.execute(text("SELECT id FROM users")).scalars()]

    assert tenant_ids == [seeded_tenants["tenant_a"]]
    assert user_ids == [seeded_tenants["user_a"]]


def test_app_role_cannot_touch_migration_state(app_engine: Engine) -> None:
    with pytest.raises(DBAPIError), app_engine.connect() as conn:
        conn.execute(text("SELECT * FROM alembic_version"))


def test_app_role_has_no_superuser_or_bypass(app_engine: Engine, test_database_url: URL) -> None:
    owner_engine = create_engine(test_database_url)
    with owner_engine.connect() as conn:
        flags = conn.execute(
            text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'ledgerops_app'")
        ).one()
    owner_engine.dispose()

    assert flags == (False, False)
