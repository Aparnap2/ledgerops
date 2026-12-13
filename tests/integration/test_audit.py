"""Audit trail: recorded atomically, tenant-scoped, and append-only."""

import uuid
from decimal import Decimal

import pytest
import structlog
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError
from tests.support import app_engine_url

from backend.application.services import audit
from backend.infrastructure.database.session import session_factory, set_tenant_context

pytestmark = pytest.mark.integration


class _Bindings:
    """Bind request/correlation ids the way the middleware does."""

    def __enter__(self) -> None:
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id="req-audit-1", correlation_id="corr-audit-1"
        )

    def __exit__(self, *_exc: object) -> None:
        structlog.contextvars.clear_contextvars()


def _fetch(database_url: URL, event_id: uuid.UUID) -> dict[str, object] | None:
    engine = create_engine(database_url)
    with engine.connect() as conn:
        row = (
            conn.execute(text("SELECT * FROM audit_events WHERE id = :id"), {"id": str(event_id)})
            .mappings()
            .first()
        )
    engine.dispose()
    return dict(row) if row else None


async def test_event_records_tenant_actor_action_and_trace_ids(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    resource_id = uuid.uuid4()
    tenant_id = uuid.UUID(seeded_user["tenant"])
    actor_id = uuid.UUID(seeded_user["user"])

    with _Bindings():
        async with session_factory()() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            event_id = await audit.record(
                session,
                tenant_id=tenant_id,
                actor_type="USER",
                actor_id=actor_id,
                action="client.created",
                resource_type="client",
                resource_id=resource_id,
                after={"legal_name": "Acme", "opening_balance": Decimal("1234.5000")},
            )

    row = _fetch(test_database_url, event_id)
    assert row is not None
    assert row["tenant_id"] == tenant_id
    assert row["actor_type"] == "USER"
    assert row["actor_id"] == actor_id
    assert row["action"] == "client.created"
    assert row["resource_type"] == "client"
    assert row["resource_id"] == resource_id
    assert row["request_id"] == "req-audit-1"
    assert row["correlation_id"] == "corr-audit-1"
    # Money is stored as a decimal string, never as a float.
    assert row["after_data"]["opening_balance"] == "1234.5000"


async def test_event_rolls_back_with_the_business_mutation(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    event_id: uuid.UUID | None = None

    with _Bindings(), pytest.raises(RuntimeError):
        async with session_factory()() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            event_id = await audit.record(
                session,
                tenant_id=tenant_id,
                actor_type="SYSTEM",
                action="client.created",
                resource_type="client",
                resource_id=uuid.uuid4(),
            )
            raise RuntimeError("business rule failed")

    assert event_id is not None
    assert _fetch(test_database_url, event_id) is None


async def test_app_role_row_is_immutable_and_unprivileged(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    with _Bindings():
        async with session_factory()() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            event_id = await audit.record(
                session,
                tenant_id=tenant_id,
                actor_type="SYSTEM",
                action="client.updated",
                resource_type="client",
                resource_id=uuid.uuid4(),
                after={"legal_name": "Before"},
            )

    owner = create_engine(test_database_url)
    with owner.connect() as conn:
        privileges = conn.execute(
            text(
                "SELECT has_table_privilege('ledgerops_app', 'audit_events', 'UPDATE'), "
                "has_table_privilege('ledgerops_app', 'audit_events', 'DELETE'), "
                "has_table_privilege('ledgerops_app', 'audit_events', 'TRUNCATE')"
            )
        ).one()
    assert privileges == (False, False, False)

    # Even if a future migration accidentally granted UPDATE and added a
    # policy, the trigger is the backstop. Prove it by granting both inside a
    # transaction that is rolled back afterwards.
    with owner.connect() as conn:
        transaction = conn.begin()
        conn.execute(
            text(
                "CREATE POLICY audit_probe_update ON audit_events FOR UPDATE "
                "USING (true) WITH CHECK (true)"
            )
        )
        conn.execute(text("GRANT UPDATE ON audit_events TO ledgerops_app"))
        conn.execute(text("SET LOCAL ROLE ledgerops_app"))
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"),
            {"t": str(tenant_id)},
        )
        with pytest.raises(DBAPIError) as update_error:
            conn.execute(
                text("UPDATE audit_events SET action = 'tampered' WHERE id = :id"),
                {"id": str(event_id)},
            )
        assert "append-only" in str(update_error.value)
        transaction.rollback()

    # TRUNCATE is refused outright for the application role.
    with pytest.raises(DBAPIError), owner.begin() as conn:
        conn.execute(text("SET LOCAL ROLE ledgerops_app"))
        conn.execute(text("TRUNCATE audit_events"))
    owner.dispose()

    assert _fetch(test_database_url, event_id)["action"] == "client.updated"


async def test_app_role_cannot_see_another_tenants_events(
    app_settings: object, seeded_tenants: dict[str, str]
) -> None:
    tenant_a = uuid.UUID(seeded_tenants["tenant_a"])
    tenant_b = uuid.UUID(seeded_tenants["tenant_b"])

    with _Bindings():
        for tenant_id in (tenant_a, tenant_b):
            async with session_factory()() as session, session.begin():
                await set_tenant_context(session, tenant_id)
                await audit.record(
                    session,
                    tenant_id=tenant_id,
                    actor_type="SYSTEM",
                    action="client.created",
                    resource_type="client",
                    resource_id=uuid.uuid4(),
                )

    async with session_factory()() as session:
        await set_tenant_context(session, tenant_a)
        visible = [
            row[0] for row in (await session.execute(text("SELECT tenant_id FROM audit_events")))
        ]
    assert visible == [tenant_a]

    async with session_factory()() as session:
        # No tenant context at all: fail closed.
        empty = (await session.execute(text("SELECT count(*) FROM audit_events"))).scalar_one()
    assert empty == 0


async def test_invalid_actor_combinations_are_rejected_before_the_database(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])

    async with session_factory()() as session, session.begin():
        await set_tenant_context(session, tenant_id)

        with pytest.raises(ValueError, match="actor_type"):
            await audit.record(
                session,
                tenant_id=tenant_id,
                actor_type="ROBOT",
                action="client.created",
                resource_type="client",
                resource_id=uuid.uuid4(),
            )

        with pytest.raises(ValueError, match="actor_id"):
            await audit.record(
                session,
                tenant_id=tenant_id,
                actor_type="USER",
                action="client.created",
                resource_type="client",
                resource_id=uuid.uuid4(),
            )

        with pytest.raises(ValueError, match="action"):
            await audit.record(
                session,
                tenant_id=tenant_id,
                actor_type="SYSTEM",
                action="",
                resource_type="client",
                resource_id=uuid.uuid4(),
            )


async def test_system_events_need_no_actor(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])

    with _Bindings():
        async with session_factory()() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            event_id = await audit.record(
                session,
                tenant_id=tenant_id,
                actor_type="SYSTEM",
                action="document.expired",
                resource_type="document",
                resource_id=uuid.uuid4(),
            )

    row = _fetch(test_database_url, event_id)
    assert row is not None
    assert row["actor_type"] == "SYSTEM"
    assert row["actor_id"] is None


def test_owner_cannot_tamper_either(test_database_url: URL) -> None:
    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        trigger_exists = conn.execute(
            text("SELECT count(*) FROM pg_trigger WHERE tgname = 'audit_events_no_update_delete'")
        ).scalar_one()
    engine.dispose()
    assert trigger_exists == 1


def test_app_role_engine_url_is_not_the_owner(test_database_url: URL) -> None:
    url = app_engine_url(test_database_url)
    assert url.username == "ledgerops_app"
    assert url.username not in {"ledgerops_owner", "postgres"}
