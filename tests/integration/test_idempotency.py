"""Idempotency: replay, key reuse, concurrency and tenant scoping."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL

from backend.application.services import idempotency as idem
from backend.infrastructure.database.session import session_factory, set_tenant_context

pytestmark = pytest.mark.integration

OPERATION = "client.create"


def _payload(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"legal_name": "Acme Pvt Ltd", "opening_balance": "0.0000"}
    body.update(overrides)
    return body


async def _run(
    tenant_id: uuid.UUID,
    key: str,
    *,
    payload: dict[str, Any] | None = None,
    response: dict[str, Any] | None = None,
    status_code: int = 201,
    ttl_seconds: int = idem.DEFAULT_TTL_SECONDS,
) -> idem.Replay | None:
    """Claim, do the work, store the response — all in one transaction."""
    body = payload if payload is not None else _payload()
    stored = response if response is not None else {"id": str(uuid.uuid4()), **body}
    async with session_factory()() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        replay = await idem.begin(
            session,
            tenant_id=tenant_id,
            operation=OPERATION,
            key=key,
            payload=body,
            ttl_seconds=ttl_seconds,
        )
        if replay is not None:
            return replay
        await idem.complete(
            session,
            tenant_id=tenant_id,
            operation=OPERATION,
            key=key,
            status_code=status_code,
            body=stored,
        )
        return None


async def test_second_request_replays_the_stored_response(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    key = "key-replay"

    first = await _run(tenant_id, key, response={"id": "fixed-id", "legal_name": "Acme Pvt Ltd"})
    assert first is None  # the caller owned the key and performed the work

    second = await _run(
        tenant_id, key, response={"id": "SHOULD-NOT-BE-USED", "legal_name": "Acme Pvt Ltd"}
    )
    assert second is not None
    assert second.status_code == 201
    assert second.body == {"id": "fixed-id", "legal_name": "Acme Pvt Ltd"}


async def test_same_key_with_a_different_body_is_rejected(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    key = "key-conflict"

    await _run(tenant_id, key, payload=_payload(legal_name="Acme Pvt Ltd"))

    with pytest.raises(idem.IdempotencyError) as error:
        await _run(tenant_id, key, payload=_payload(legal_name="Different Ltd"))

    assert error.value.code == "IDEMPOTENCY_KEY_REUSED"
    assert error.value.status_code == 409


def test_body_key_order_does_not_change_the_hash() -> None:
    assert idem.request_hash({"a": 1, "b": 2}) == idem.request_hash({"b": 2, "a": 1})
    assert idem.request_hash({"a": 1}) != idem.request_hash({"a": 2})


async def test_concurrent_duplicates_execute_exactly_once(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    key = "key-concurrent"
    executions: list[str] = []

    async def attempt(name: str) -> idem.Replay | None:
        body = _payload()
        async with session_factory()() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            replay = await idem.begin(
                session,
                tenant_id=tenant_id,
                operation=OPERATION,
                key=key,
                payload=body,
            )
            if replay is not None:
                return replay
            # Hold the claim open so the duplicate really has to wait on the
            # unique index rather than racing to a trivially fast commit.
            await asyncio.sleep(0.2)
            await idem.complete(
                session,
                tenant_id=tenant_id,
                operation=OPERATION,
                key=key,
                status_code=201,
                body={"winner": name},
            )
            executions.append(name)
            return None

    results = await asyncio.gather(attempt("a"), attempt("b"), return_exceptions=True)

    errors = [r for r in results if isinstance(r, BaseException)]
    assert not errors, errors

    assert len(executions) == 1, executions
    replays = [r for r in results if isinstance(r, idem.Replay)]
    assert len(replays) == 1
    assert replays[0].body == {"winner": executions[0]}


async def test_a_failed_request_releases_the_key(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    key = "key-rollback"

    with pytest.raises(RuntimeError, match="business failure"):
        async with session_factory()() as session, session.begin():
            await set_tenant_context(session, tenant_id)
            claimed = await idem.begin(
                session,
                tenant_id=tenant_id,
                operation=OPERATION,
                key=key,
                payload=_payload(),
            )
            assert claimed is None
            raise RuntimeError("business failure")

    # The claim rolled back with the transaction, so a retry may proceed.
    retried = await _run(tenant_id, key, response={"id": "after-retry"})
    assert retried is None

    replay = await _run(tenant_id, key, response={"id": "ignored"})
    assert replay is not None
    assert replay.body == {"id": "after-retry"}


async def test_keys_are_scoped_by_tenant(
    app_settings: object, seeded_tenants: dict[str, str]
) -> None:
    tenant_a = uuid.UUID(seeded_tenants["tenant_a"])
    tenant_b = uuid.UUID(seeded_tenants["tenant_b"])
    key = "shared-key"

    a = await _run(tenant_a, key, response={"tenant": "a"})
    b = await _run(tenant_b, key, response={"tenant": "b"})

    assert a is None and b is None  # each tenant owns its own key namespace

    assert (await _run(tenant_a, key, response={"tenant": "ignored"})).body == {"tenant": "a"}
    assert (await _run(tenant_b, key, response={"tenant": "ignored"})).body == {"tenant": "b"}


async def test_keys_are_scoped_by_operation(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    key = "same-key-different-op"

    await _run(tenant_id, key, response={"op": "create"})

    async with session_factory()() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        claimed = await idem.begin(
            session,
            tenant_id=tenant_id,
            operation="client.update",
            key=key,
            payload=_payload(),
        )
    assert claimed is None  # a different operation starts fresh


async def test_entries_are_invisible_to_another_tenant(
    app_settings: object, seeded_tenants: dict[str, str]
) -> None:
    tenant_a = uuid.UUID(seeded_tenants["tenant_a"])
    tenant_b = uuid.UUID(seeded_tenants["tenant_b"])

    await _run(tenant_a, "secret-key", response={"ok": True})

    async with session_factory()() as session:
        await set_tenant_context(session, tenant_b)
        visible = (
            await session.execute(
                text("SELECT count(*) FROM idempotency_keys WHERE key = 'secret-key'")
            )
        ).scalar_one()
    assert visible == 0

    async with session_factory()() as session:
        # No tenant context at all: fail closed.
        without_context = (
            await session.execute(text("SELECT count(*) FROM idempotency_keys"))
        ).scalar_one()
    assert without_context == 0


async def test_blank_key_is_rejected_before_touching_the_database(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])

    async with session_factory()() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        with pytest.raises(idem.IdempotencyError) as error:
            await idem.begin(
                session,
                tenant_id=tenant_id,
                operation=OPERATION,
                key="   ",
                payload=_payload(),
            )
    assert error.value.code == "IDEMPOTENCY_KEY_REQUIRED"
    assert error.value.status_code == 400


async def test_expired_key_is_reclaimed(app_settings: object, seeded_user: dict[str, str]) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    key = "key-ttl"

    # Claim and complete a key that is already past its TTL.
    now = datetime.now(UTC)
    async with session_factory()() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        assert (
            await idem.begin(
                session,
                tenant_id=tenant_id,
                operation=OPERATION,
                key=key,
                payload=_payload(),
                ttl_seconds=0,
                now=now - timedelta(seconds=1),
            )
            is None
        )
        await idem.complete(
            session,
            tenant_id=tenant_id,
            operation=OPERATION,
            key=key,
            status_code=201,
            body={"stale": True},
            now=now - timedelta(seconds=1),
        )

    # A later request may claim it again instead of replaying the stale body.
    reclaimed = await _run(tenant_id, key, response={"fresh": True}, ttl_seconds=60)
    assert reclaimed is None

    replay = await _run(tenant_id, key, response={"ignored": True}, ttl_seconds=60)
    assert replay is not None
    assert replay.body == {"fresh": True}


async def test_purge_removes_only_expired_rows(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])

    await _run(tenant_id, "live-key", ttl_seconds=3600, response={"live": True})
    async with session_factory()() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        await idem.begin(
            session,
            tenant_id=tenant_id,
            operation=OPERATION,
            key="dead-key",
            payload=_payload(),
            ttl_seconds=0,
            now=datetime.now(UTC) - timedelta(hours=1),
        )

    async with session_factory()() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        removed = await idem.purge_expired(session, tenant_id=tenant_id)

    assert removed == 1
    replay = await _run(tenant_id, "live-key", response={"ignored": True}, ttl_seconds=3600)
    assert replay is not None and replay.body == {"live": True}


async def test_completed_row_carries_status_and_timestamp(
    app_settings: object, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    await _run(tenant_id, "key-fields", status_code=202, response={"queued": True})

    from sqlalchemy import create_engine

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT status, response_status, completed_at, expires_at "
                "FROM idempotency_keys WHERE key = 'key-fields'"
            )
        ).one()
    engine.dispose()

    assert row.status == "COMPLETED"
    assert row.response_status == 202
    assert row.completed_at is not None
    assert row.expires_at > row.completed_at
