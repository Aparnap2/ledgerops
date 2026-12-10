"""Transactional outbox: atomic enqueue, SKIP-LOCKED relay, consumer claims."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import structlog
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from backend.application.services import outbox as outbox_service
from backend.application.services.outbox_relay import RelayEvent, relay_once
from backend.infrastructure.database.session import session_factory, set_tenant_context

pytestmark = pytest.mark.integration


def _owner_url(test_database_url: URL) -> str:
    return test_database_url.render_as_string(hide_password=False)


async def _enqueue(
    tenant_id: uuid.UUID, aggregate_id: uuid.UUID, event_type: str = "document.uploaded"
) -> uuid.UUID:
    async with session_factory()() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        return await outbox_service.enqueue(
            session,
            tenant_id=tenant_id,
            aggregate_type="document",
            aggregate_id=aggregate_id,
            event_type=event_type,
            payload={"status": "RECEIVED"},
        )


def _row(database_url: URL, event_id: uuid.UUID) -> dict[str, object]:
    engine = create_engine(database_url)
    with engine.connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT status, attempts, last_error, processed_at FROM outbox_events WHERE id = :id"
                ),
                {"id": str(event_id)},
            )
            .mappings()
            .one()
        )
    engine.dispose()
    return dict(row)


async def test_enqueue_rolls_back_with_the_business_transaction(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    aggregate_id = uuid.uuid4()
    event_id: uuid.UUID | None = None

    with pytest.raises(RuntimeError, match="business failure"):
        async with session_factory()() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            event_id = await outbox_service.enqueue(
                session,
                tenant_id=tenant_id,
                aggregate_type="document",
                aggregate_id=aggregate_id,
                event_type="document.uploaded",
                payload={"status": "RECEIVED"},
            )
            raise RuntimeError("business failure")

    assert event_id is not None
    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        count = conn.execute(
            text("SELECT count(*) FROM outbox_events WHERE id = :id"), {"id": str(event_id)}
        ).scalar_one()
    engine.dispose()
    assert count == 0


async def test_relay_delivers_and_marks_done(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(correlation_id="corr-outbox-1")
    try:
        event_id = await _enqueue(tenant_id, uuid.uuid4())
    finally:
        structlog.contextvars.clear_contextvars()

    delivered: list[RelayEvent] = []
    counts = relay_once(
        _owner_url(test_database_url),
        delivered.append,
        known_event_types={"document.uploaded"},
    )

    assert counts["done"] == 1
    assert [e.id for e in delivered] == [event_id]
    assert delivered[0].correlation_id == "corr-outbox-1"
    assert delivered[0].payload == {"status": "RECEIVED"}

    row = _row(test_database_url, event_id)
    assert row["status"] == "DONE"
    assert row["processed_at"] is not None
    assert row["attempts"] == 1


async def test_relay_crash_returns_event_to_pending_then_delivers(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    event_id = await _enqueue(tenant_id, uuid.uuid4())
    now = datetime.now(UTC)

    def crashing(_event: RelayEvent) -> None:
        raise RuntimeError("publisher crashed")

    first = relay_once(
        _owner_url(test_database_url),
        crashing,
        known_event_types={"document.uploaded"},
        now=now,
    )
    assert first["retry"] == 1
    row = _row(test_database_url, event_id)
    assert row["status"] == "PENDING"
    assert row["attempts"] == 1
    assert "publisher crashed" in str(row["last_error"])

    # Still in backoff at `now`; deliverable once available_at passes.
    delivered: list[RelayEvent] = []
    early = relay_once(
        _owner_url(test_database_url),
        delivered.append,
        known_event_types={"document.uploaded"},
        now=now,
    )
    assert early["claimed"] == 0

    second = relay_once(
        _owner_url(test_database_url),
        delivered.append,
        known_event_types={"document.uploaded"},
        now=now + timedelta(minutes=5),
    )
    assert second["done"] == 1
    assert [e.id for e in delivered] == [event_id]
    assert _row(test_database_url, event_id)["status"] == "DONE"


async def test_concurrent_relays_never_double_claim(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    event_ids = [await _enqueue(tenant_id, uuid.uuid4()) for _ in range(6)]

    published: list[uuid.UUID] = []
    lock = threading.Lock()

    def publish(event: RelayEvent) -> None:
        with lock:
            published.append(event.id)

    threads = [
        threading.Thread(
            target=relay_once,
            kwargs={
                "database_url": _owner_url(test_database_url),
                "publish": publish,
                "known_event_types": {"document.uploaded"},
                "worker_id": f"relay-{i}",
            },
        )
        for i in range(3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(published) == sorted(event_ids)
    assert len(published) == len(set(published))


async def test_unrouted_event_fails_terminally(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    event_id = await _enqueue(tenant_id, uuid.uuid4(), event_type="mystery.event")

    counts = relay_once(_owner_url(test_database_url), lambda _e: None, known_event_types=set())
    assert counts["failed"] == 1
    row = _row(test_database_url, event_id)
    assert row["status"] == "FAILED"
    assert "no route" in str(row["last_error"])


async def test_consumer_claim_is_idempotent(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    event_id = await _enqueue(tenant_id, uuid.uuid4())

    results: list[bool] = []
    for _ in range(2):
        async with session_factory()() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            results.append(
                await outbox_service.claim_processed_event(
                    session, tenant_id=tenant_id, event_id=event_id
                )
            )

    assert results == [True, False]
