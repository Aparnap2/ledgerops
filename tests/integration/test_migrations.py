import uuid

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError
from tests.integration.conftest import _alembic_config

pytestmark = pytest.mark.integration

EXPECTED_TABLES = {"tenants", "users", "memberships", "clients", "accounting_periods"}


def test_models_match_migrations(migrated_database: object) -> None:
    command.check(migrated_database)  # type: ignore[arg-type]


def test_expected_tables_and_constraints(migrated_database: object, test_database_url: URL) -> None:
    engine = create_engine(test_database_url)
    inspector = inspect(engine)

    assert set(inspector.get_table_names()) >= EXPECTED_TABLES

    period_fks = inspector.get_foreign_keys("accounting_periods")
    composite = [fk for fk in period_fks if fk["constrained_columns"] == ["tenant_id", "client_id"]]
    assert composite, "accounting_periods must have a tenant-aware composite foreign key"
    assert composite[0]["referred_columns"] == ["tenant_id", "id"]

    engine.dispose()


def test_composite_fk_blocks_cross_tenant_period(db_connection: object) -> None:
    connection = db_connection
    tenant_a, tenant_b, client_b = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())

    connection.execute(  # type: ignore[attr-defined]
        text("INSERT INTO tenants (id, name, slug) VALUES (:id, :name, :slug)"),
        [
            {"id": tenant_a, "name": "Tenant A", "slug": "tenant-a"},
            {"id": tenant_b, "name": "Tenant B", "slug": "tenant-b"},
        ],
    )
    connection.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO clients (id, tenant_id, legal_name) VALUES (:id, :tenant_id, :legal_name)"
        ),
        {"id": client_b, "tenant_id": tenant_b, "legal_name": "Client B"},
    )

    with pytest.raises(IntegrityError):
        connection.execute(  # type: ignore[attr-defined]
            text(
                "INSERT INTO accounting_periods "
                "(tenant_id, client_id, period_start, period_end) "
                "VALUES (:tenant_id, :client_id, '2026-01-01', '2026-01-31')"
            ),
            {"tenant_id": tenant_a, "client_id": client_b},
        )


def test_migration_upgrades_and_downgrades_cleanly(roundtrip_database: URL) -> None:
    config = _alembic_config(roundtrip_database)

    command.upgrade(config, "head")
    engine = create_engine(roundtrip_database)
    assert set(inspect(engine).get_table_names()) >= EXPECTED_TABLES
    engine.dispose()

    command.downgrade(config, "base")
    engine = create_engine(roundtrip_database)
    assert not (EXPECTED_TABLES & set(inspect(engine).get_table_names()))
    engine.dispose()

    command.upgrade(config, "head")
