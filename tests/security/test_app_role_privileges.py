"""The application role cannot escalate privileges or escape RLS."""

import uuid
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


def test_app_role_is_unprivileged(app_engine: Engine) -> None:
    with app_engine.connect() as conn:
        role = conn.execute(
            text(
                "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole "
                "FROM pg_roles WHERE rolname = 'ledgerops_app'"
            )
        ).one()
        insert_tenants = conn.execute(
            text("SELECT has_table_privilege('ledgerops_app', 'tenants', 'INSERT')")
        ).scalar_one()
        insert_users = conn.execute(
            text("SELECT has_table_privilege('ledgerops_app', 'users', 'INSERT')")
        ).scalar_one()
        mutate_audit = conn.execute(
            text(
                "SELECT has_table_privilege('ledgerops_app', 'audit_events', 'UPDATE'), "
                "has_table_privilege('ledgerops_app', 'audit_events', 'DELETE'), "
                "has_table_privilege('ledgerops_app', 'audit_events', 'TRUNCATE')"
            )
        ).one()

    assert role.rolsuper is False
    assert role.rolbypassrls is False
    assert role.rolcreatedb is False
    assert role.rolcreaterole is False
    assert insert_tenants is False
    assert insert_users is False
    assert mutate_audit == (False, False, False)


def test_app_role_cannot_insert_firms_directly(app_engine: Engine) -> None:
    with pytest.raises(DBAPIError), app_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tenants (name, slug) VALUES ('Rogue', :slug)"),
            {"slug": f"rogue-{uuid.uuid4().hex[:8]}"},
        )


def test_app_role_cannot_insert_users_directly(app_engine: Engine) -> None:
    with pytest.raises(DBAPIError), app_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (email, full_name) VALUES (:e, 'Rogue')"),
            {"e": f"rogue-{uuid.uuid4().hex[:8]}@example.com"},
        )


def test_app_role_cannot_disable_row_level_security(app_engine: Engine) -> None:
    with pytest.raises(DBAPIError), app_engine.begin() as conn:
        conn.execute(text("ALTER TABLE clients DISABLE ROW LEVEL SECURITY"))


def test_app_role_cannot_drop_a_policy(app_engine: Engine) -> None:
    with pytest.raises(DBAPIError), app_engine.begin() as conn:
        conn.execute(text("DROP POLICY clients_select ON clients"))


def test_app_role_cannot_switch_to_the_owner_role(app_engine: Engine) -> None:
    with pytest.raises(DBAPIError), app_engine.begin() as conn:
        conn.execute(text("SET ROLE ledgerops_owner"))


def test_app_role_cannot_truncate_audit(app_engine: Engine) -> None:
    with pytest.raises(DBAPIError), app_engine.begin() as conn:
        conn.execute(text("TRUNCATE audit_events"))


def test_app_role_can_invite_through_the_narrow_function(
    app_engine: Engine, test_database_url: URL
) -> None:
    email = f"invited-{uuid.uuid4().hex[:8]}@example.com"

    with app_engine.connect() as conn, conn.begin():
        user_id = conn.execute(
            text("SELECT app_invite_user(:email, :name)"),
            {"email": email.upper(), "name": "Invited Person"},
        ).scalar_one()

    owner = create_engine(test_database_url)
    with owner.connect() as conn:
        stored = conn.execute(
            text("SELECT email, full_name FROM users WHERE id = :id"), {"id": str(user_id)}
        ).one()
    with owner.begin() as conn:
        conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": str(user_id)})
    owner.dispose()

    assert stored.email == email  # normalised to lower case by the function
    assert stored.full_name == "Invited Person"
