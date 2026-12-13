"""Email integrations: webhook auth/dedupe, ingestion, reconciliation, DLQ."""

import asyncio
import base64
import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from tests.support import app_async_url, app_engine_url

from apps.api.main import create_app
from apps.worker.celery_app import app as celery_app
from apps.worker.dlq import configure_dlq
from backend.application.services.outbox_relay import relay_once
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine

pytestmark = pytest.mark.integration

SECRET = "test-webhook-secret"


def _settings(test_database_url: URL, tmp_path: Path) -> Settings:
    return get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False),
            "database_url_sync": test_database_url.render_as_string(hide_password=False),
            "local_storage_root": str(tmp_path / "storage"),
            "gmail_api_base_url": "http://localhost:3001",
        }
    )


@asynccontextmanager
async def _client(
    test_database_url: URL, tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, Settings]]:
    settings = _settings(test_database_url, tmp_path)
    configure_engine(settings.database_url)
    fastapi_app = create_app(settings)
    fastapi_app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(
            transport=ASGITransport(app=fastapi_app, raise_app_exceptions=False),
            base_url="http://api.local",
        ) as client:
            yield client, settings
    finally:
        await dispose_engine()


@pytest.fixture()
async def gmail_api(
    test_database_url: URL,
    seeded_user: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncClient, Settings, str]]:
    settings = _settings(test_database_url, tmp_path)
    monkeypatch.setattr("apps.worker.integration_tasks.get_settings", lambda: settings)
    monkeypatch.setattr("apps.worker.email_tasks.get_settings", lambda: settings)

    engine = create_engine(test_database_url)
    connection_id = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE clients SET email = 'billing@acme.example' WHERE id = :cid"),
            {"cid": seeded_user["client"]},
        )
        conn.execute(
            text(
                "INSERT INTO integration_connections "
                "(id, tenant_id, provider, external_mailbox_id, status, history_cursor, "
                " watch_expires_at, webhook_secret_hash) "
                "VALUES (:id, :t, 'GMAIL', :mailbox, 'ACTIVE', '1000', :exp, :hash)"
            ),
            {
                "mailbox": f"me-{uuid.uuid4().hex[:8]}",
                "id": connection_id,
                "t": seeded_user["tenant"],
                "exp": datetime.now(UTC) + timedelta(days=30),
                "hash": hashlib.sha256(SECRET.encode()).hexdigest(),
            },
        )
    engine.dispose()

    async with _client(test_database_url, tmp_path) as (client, resolved):
        yield client, resolved, connection_id


@pytest.fixture()
def eager() -> None:
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    yield
    celery_app.conf.task_always_eager = previous


def _notify(
    api: AsyncClient, connection_id: str, message_id: str, event_id: str, secret: str = SECRET
):
    data = base64.urlsafe_b64encode(
        json.dumps(
            {"historyId": "1001", "messages": [{"id": message_id, "historyId": "1001"}]}
        ).encode()
    ).decode()
    return api.post(
        "/api/integrations/gmail/notifications",
        json={
            "message": {"data": data, "messageId": event_id},
            "subscription": "projects/demo/subscriptions/gmail-events",
        },
        headers={"X-Connection-Id": connection_id, "X-Webhook-Secret": secret},
    )


def _relay(test_database_url: URL) -> dict[str, int]:
    from apps.worker import integration_tasks  # noqa: F401 - registers routes
    from apps.worker.outbox_tasks import _publish

    return relay_once(
        test_database_url.render_as_string(hide_password=False),
        _publish,
        known_event_types={"integration.message_received"},
    )


def _scalar(test_database_url: URL, sql: str, params: dict[str, object]) -> object:
    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        value = conn.execute(text(sql), params).scalar_one()
    engine.dispose()
    return value


async def test_webhook_rejects_bad_secret_and_unknown_connection(
    gmail_api: tuple[AsyncClient, Settings, str],
) -> None:
    api, _settings, connection_id = gmail_api

    bad_secret = await _notify(api, connection_id, "msg-1", "evt-1", secret="wrong")
    assert bad_secret.status_code == 401

    unknown = await _notify(api, str(uuid.uuid4()), "msg-1", "evt-2")
    assert unknown.status_code == 401


async def test_notification_ingests_document_and_duplicate_is_acknowledged(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings, connection_id = gmail_api

    first = await _notify(api, connection_id, "msg-1", "evt-100")
    assert first.status_code == 202, first.text
    assert first.json() == {"received": 1, "duplicates": 0}

    counts = _relay(test_database_url)
    assert counts["done"] == 1

    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t AND source_channel = 'EMAIL'",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT status FROM integration_events WHERE connection_id = :c",
            {"c": connection_id},
        )
        == "COMPLETED"
    )

    duplicate = await _notify(api, connection_id, "msg-1", "evt-100")
    assert duplicate.status_code == 202
    assert duplicate.json() == {"received": 0, "duplicates": 1}

    # Same message under a fresh event id: consumed but no new document.
    again = await _notify(api, connection_id, "msg-1", "evt-101")
    assert again.json()["received"] == 1
    _relay(test_database_url)
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )


async def test_unknown_sender_fails_receipt_without_document(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings, connection_id = gmail_api

    response = await _notify(api, connection_id, "msg-unknown", "evt-unknown")
    assert response.status_code == 202
    _relay(test_database_url)

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT status, last_error FROM integration_events WHERE connection_id = :c"),
            {"c": connection_id},
        ).one()
    engine.dispose()
    assert row.status == "FAILED"
    assert "CLIENT_UNRESOLVED" in str(row.last_error)
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 0
    )


async def test_reconciliation_recovers_missed_notification(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    from apps.worker.integration_tasks import reconcile_tick

    api, _settings, connection_id = gmail_api
    assert (await _notify(api, connection_id, "msg-1", "evt-200")).status_code == 202
    _relay(test_database_url)
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )

    # Simulate the missed-notification world: downstream state wiped, cursor reset.
    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM documents WHERE tenant_id = :t"), {"t": seeded_user["tenant"]}
        )
        conn.execute(
            text("DELETE FROM integration_events WHERE tenant_id = :t"),
            {"t": seeded_user["tenant"]},
        )
        conn.execute(
            text("DELETE FROM outbox_events WHERE tenant_id = :t"),
            {"t": seeded_user["tenant"]},
        )
        conn.execute(
            text("DELETE FROM processed_events WHERE tenant_id = :t"),
            {"t": seeded_user["tenant"]},
        )
        conn.execute(
            text("DELETE FROM idempotency_keys WHERE tenant_id = :t"),
            {"t": seeded_user["tenant"]},
        )
        conn.execute(
            text("DELETE FROM integration_message_claims WHERE tenant_id = :t"),
            {"t": seeded_user["tenant"]},
        )
        conn.execute(
            text("UPDATE integration_connections SET history_cursor = '1000' WHERE id = :id"),
            {"id": connection_id},
        )
    engine.dispose()

    result = reconcile_tick()
    assert result["created"] >= 1
    _relay(test_database_url)

    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT history_cursor FROM integration_connections WHERE id = :id",
            {"id": connection_id},
        )
        == "1002"
    )


@pytest.mark.parametrize(
    ("message_id", "exception_type"),
    [("msg-429", "ProviderRateLimited"), ("msg-500", "ProviderUnavailable")],
)
async def test_provider_failures_retry_then_dead_letter(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
    dlq_database: None,
    message_id: str,
    exception_type: str,
) -> None:
    api, _settings, connection_id = gmail_api
    response = await _notify(api, connection_id, message_id, f"evt-{message_id}")
    assert response.status_code == 202, response.text

    _relay(test_database_url)

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT exception_type, attempts FROM dead_letter_tasks "
                "WHERE task_name = 'ledgerops.integrations.process_message' "
                "ORDER BY created_at DESC LIMIT 1"
            )
        ).one()
    engine.dispose()
    assert row.exception_type == exception_type
    assert row.attempts == 4


@pytest.fixture()
def dlq_database(test_database_url: URL) -> None:
    configure_dlq(app_engine_url(test_database_url).render_as_string(hide_password=False))
    yield
    configure_dlq(None)


async def test_renew_subscription_extends_watch(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    from apps.worker.integration_tasks import renew_subscriptions_tick

    _api, _settings, connection_id = gmail_api
    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE integration_connections SET watch_expires_at = now() - interval '1 day' WHERE id = :id"
            ),
            {"id": connection_id},
        )
    engine.dispose()

    result = renew_subscriptions_tick()
    assert result["renewed"] == 1

    expiry = _scalar(
        test_database_url,
        "SELECT watch_expires_at FROM integration_connections WHERE id = :id",
        {"id": connection_id},
    )
    assert expiry > datetime.now(UTC) + timedelta(days=365)


def test_imap_poll_disabled_by_default_and_not_scheduled() -> None:
    from apps.worker.email_tasks import poll_email

    assert "ledgerops.email.poll" not in celery_app.conf.beat_schedule
    result = poll_email()
    assert result["enabled"] is False  # type: ignore[comparison-overlap]


def _receipts_for(
    test_database_url: URL, connection_id: str, message_id: str
) -> list[dict[str, object]]:
    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT id, status, document_ids FROM integration_events "
                    "WHERE connection_id = :c AND provider_message_id = :m ORDER BY created_at"
                ),
                {"c": connection_id, "m": message_id},
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(r) for r in rows]


def _event_for(
    receipt: dict[str, object], connection_id: str, message_id: str
) -> dict[str, object]:
    return {
        "receipt_id": str(receipt["id"]),
        "connection_id": connection_id,
        "provider_message_id": message_id,
    }


async def test_concurrent_duplicate_notifications_ingest_once(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from apps.worker.integration_tasks import process_message
    from backend.infrastructure.integrations.gmail.client import gmail_adapter

    api, _settings, connection_id = gmail_api
    assert (await _notify(api, connection_id, "msg-1", "evt-conc-1")).status_code == 202
    assert (await _notify(api, connection_id, "msg-1", "evt-conc-2")).status_code == 202

    real_adapter = gmail_adapter("http://localhost:3001")

    class SlowAdapter:
        def fetch_message(self, message_id: str):  # type: ignore[no-untyped-def]
            time.sleep(1.0)
            return real_adapter.fetch_message(message_id)

        def fetch_attachment(self, mid: str, aid: str) -> bytes:
            return real_adapter.fetch_attachment(mid, aid)

        def list_history_since(self, cursor: object) -> object:
            return real_adapter.list_history_since(cursor)  # type: ignore[arg-type]

        def renew_subscription(self, mailbox: str):  # type: ignore[no-untyped-def]
            return real_adapter.renew_subscription(mailbox)

    monkeypatch.setattr(
        "apps.worker.integration_tasks._adapter_for",
        lambda provider, settings: SlowAdapter(),
    )

    receipts = _receipts_for(test_database_url, connection_id, "msg-1")
    assert len(receipts) == 2
    events = [_event_for(r, connection_id, "msg-1") for r in receipts]

    barrier = threading.Barrier(2)

    def run(event: dict[str, object]) -> dict[str, object]:
        barrier.wait(timeout=10)
        return process_message.apply(args=[event]).get(timeout=30)  # type: ignore[return-value]

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, event) for event in events]
        results = [f.result(timeout=60) for f in futures]

    outcomes = [sorted(r.keys()) for r in results]
    assert ["documents", "processed"] in outcomes or ["processed"] in str(results)
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )
    final_receipts = _receipts_for(test_database_url, connection_id, "msg-1")
    assert {r["status"] for r in final_receipts} == {"COMPLETED"}
    assert len({tuple(r["document_ids"]) for r in final_receipts}) == 1  # type: ignore[arg-type]
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM integration_message_claims WHERE connection_id = :c",
            {"c": connection_id},
        )
        == 1
    )


async def test_worker_crash_after_claim_resumes_without_duplicate(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from apps.worker.integration_tasks import process_message
    from backend.domain.integrations.events import ProviderUnavailable
    from backend.infrastructure.integrations.gmail.client import gmail_adapter

    api, _settings, connection_id = gmail_api
    assert (await _notify(api, connection_id, "msg-1", "evt-crash")).status_code == 202

    real_adapter = gmail_adapter("http://localhost:3001")
    attempts = {"n": 0}
    lock = threading.Lock()

    class FlakyAdapter:
        def fetch_message(self, message_id: str):  # type: ignore[no-untyped-def]
            return real_adapter.fetch_message(message_id)

        def fetch_attachment(self, mid: str, aid: str) -> bytes:
            with lock:
                attempts["n"] += 1
                first = attempts["n"] == 1
            if first:
                raise ProviderUnavailable("transient download failure", status=503)
            return real_adapter.fetch_attachment(mid, aid)

        def list_history_since(self, cursor: object) -> object:
            return real_adapter.list_history_since(cursor)  # type: ignore[arg-type]

        def renew_subscription(self, mailbox: str):  # type: ignore[no-untyped-def]
            return real_adapter.renew_subscription(mailbox)

    monkeypatch.setattr(
        "apps.worker.integration_tasks._adapter_for",
        lambda provider, settings: FlakyAdapter(),
    )

    receipts = _receipts_for(test_database_url, connection_id, "msg-1")
    event = _event_for(receipts[0], connection_id, "msg-1")

    result = process_message.apply(args=[event]).get(timeout=30)

    assert result["processed"] is True
    assert attempts["n"] >= 2  # retried after the crash
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )
    final = _receipts_for(test_database_url, connection_id, "msg-1")
    assert final[0]["status"] == "COMPLETED"


async def test_other_tenants_connection_cannot_ingest_into_this_tenant(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings, _connection_id = gmail_api

    # The same sender address exists in BOTH tenants: routing must follow the
    # connection's tenant exclusively, never the sender alone.
    engine = create_engine(test_database_url)
    other_connection = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE clients SET email = 'billing@acme.example' WHERE id = :cid"),
            {"cid": seeded_tenants["client_b"]},
        )
        conn.execute(
            text(
                "INSERT INTO integration_connections "
                "(id, tenant_id, provider, external_mailbox_id, status, history_cursor, "
                " webhook_secret_hash) VALUES (:id, :t, 'GMAIL', :mb, 'ACTIVE', '1000', :hash)"
            ),
            {
                "id": other_connection,
                "t": seeded_tenants["tenant_b"],
                "mb": f"me-{uuid.uuid4().hex[:8]}",
                "hash": hashlib.sha256(SECRET.encode()).hexdigest(),
            },
        )
    engine.dispose()

    docs_a_before = _scalar(
        test_database_url,
        "SELECT count(*) FROM documents WHERE tenant_id = :t",
        {"t": seeded_user["tenant"]},
    )

    assert (await _notify(api, other_connection, "msg-1", "evt-other-tenant")).status_code == 202
    _relay(test_database_url)

    # Document landed in tenant B only; tenant A is untouched.
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_tenants["tenant_b"]},
        )
        == 1
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == docs_a_before
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT status FROM integration_events WHERE connection_id = :c",
            {"c": other_connection},
        )
        == "COMPLETED"
    )
    # The claim itself is scoped to tenant B.
    assert (
        str(
            _scalar(
                test_database_url,
                "SELECT tenant_id FROM integration_message_claims WHERE connection_id = :c",
                {"c": other_connection},
            )
        )
        == seeded_tenants["tenant_b"]
    )


async def test_same_receipt_two_simultaneous_executions_one_owner(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from apps.worker.integration_tasks import process_message
    from backend.infrastructure.integrations.gmail.client import gmail_adapter

    api, _settings, connection_id = gmail_api
    assert (await _notify(api, connection_id, "msg-1", "evt-same-receipt")).status_code == 202

    real_adapter = gmail_adapter("http://localhost:3001")

    class SlowAdapter:
        def fetch_message(self, message_id: str):  # type: ignore[no-untyped-def]
            time.sleep(1.0)
            return real_adapter.fetch_message(message_id)

        def fetch_attachment(self, mid: str, aid: str) -> bytes:
            return real_adapter.fetch_attachment(mid, aid)

        def list_history_since(self, cursor: object) -> object:
            return real_adapter.list_history_since(cursor)  # type: ignore[arg-type]

        def renew_subscription(self, mailbox: str):  # type: ignore[no-untyped-def]
            return real_adapter.renew_subscription(mailbox)

    monkeypatch.setattr(
        "apps.worker.integration_tasks._adapter_for",
        lambda provider, settings: SlowAdapter(),
    )

    receipts = _receipts_for(test_database_url, connection_id, "msg-1")
    assert len(receipts) == 1
    event = _event_for(receipts[0], connection_id, "msg-1")
    barrier = threading.Barrier(2)

    def run() -> dict[str, object]:
        barrier.wait(timeout=10)
        return process_message.apply(args=[event]).get(timeout=30)  # type: ignore[return-value]

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run) for _ in range(2)]
        results = [f.result(timeout=60) for f in futures]

    kinds = {tuple(sorted(r.keys())) for r in results}
    assert kinds == {("documents", "processed"), ("duplicate",)}
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT claim_generation FROM integration_message_claims WHERE connection_id = :c",
            {"c": connection_id},
        )
        == 1  # no takeover: the second execution waited, never stole ownership
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM integration_attachment_ingestions WHERE connection_id = :c",
            {"c": connection_id},
        )
        == 1
    )


async def test_stale_worker_fenced_after_takeover(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    from apps.worker.integration_tasks import (
        ClaimHandle,
        StaleClaimError,
        _finish_claim,
        _heartbeat_claim,
        process_message,
    )

    api, _settings, connection_id = gmail_api
    assert (await _notify(api, connection_id, "msg-1", "evt-stale")).status_code == 202

    # Simulate worker A's abandoned claim (expired heartbeat, generation 1).
    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO integration_message_claims "
                "(tenant_id, connection_id, provider_message_id, receipt_id, status, "
                " claim_token, claim_generation, claimed_at) "
                "VALUES (:t, :c, 'msg-1', :r, 'PROCESSING', 'token-stale-a', 1, now() - interval '11 minutes')"
            ),
            {
                "t": seeded_user["tenant"],
                "c": connection_id,
                "r": _receipts_for(test_database_url, connection_id, "msg-1")[0]["id"],
            },
        )
    engine.dispose()

    receipts = _receipts_for(test_database_url, connection_id, "msg-1")
    result = process_message.apply(args=[_event_for(receipts[0], connection_id, "msg-1")]).get(
        timeout=30
    )
    assert result["processed"] is True

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        claim = conn.execute(
            text(
                "SELECT status, claim_generation, document_ids "
                "FROM integration_message_claims WHERE connection_id = :c"
            ),
            {"c": connection_id},
        ).one()
    assert claim.status == "COMPLETED"
    assert claim.claim_generation == 2  # takeover incremented the fence

    # Stale A can neither heartbeat nor finish: both are fenced out.
    stale = ClaimHandle(token="token-stale-a", generation=1)
    with pytest.raises(StaleClaimError):
        _heartbeat_claim(
            engine,
            connection_id=connection_id,
            provider_message_id="msg-1",
            handle=stale,
        )
    assert (
        _finish_claim(
            engine,
            connection_id=connection_id,
            provider_message_id="msg-1",
            handle=stale,
            status="FAILED",
            last_error="stale worker should not land",
        )
        is False
    )
    engine.dispose()

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        after = conn.execute(
            text(
                "SELECT status, claim_generation, document_ids, last_error "
                "FROM integration_message_claims WHERE connection_id = :c"
            ),
            {"c": connection_id},
        ).one()
    engine.dispose()
    assert after.status == "COMPLETED"
    assert after.claim_generation == 2
    assert after.last_error is None
    assert len(after.document_ids) == 1


async def test_crash_after_upload_before_claim_completion_recovers(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.worker import integration_tasks
    from apps.worker.integration_tasks import process_message

    api, _settings, connection_id = gmail_api
    assert (await _notify(api, connection_id, "msg-1", "evt-crash2")).status_code == 202

    real_finish = integration_tasks._finish_claim
    calls = {"n": 0}

    observed_at_crash: dict[str, int] = {}

    def flaky_finish(*args: object, **kwargs: object) -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            # The document upload committed before this finish attempt.
            observed_at_crash["documents"] = int(
                _scalar(
                    test_database_url,
                    "SELECT count(*) FROM documents WHERE tenant_id = :t",
                    {"t": seeded_user["tenant"]},
                )
            )
            raise RuntimeError("crash after upload, before claim completion")
        return real_finish(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("apps.worker.integration_tasks._finish_claim", flaky_finish)

    receipts = _receipts_for(test_database_url, connection_id, "msg-1")
    result = process_message.apply(args=[_event_for(receipts[0], connection_id, "msg-1")]).get(
        timeout=60
    )

    assert result["processed"] is True
    assert calls["n"] >= 2
    assert observed_at_crash["documents"] == 1  # upload persisted pre-crash
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM integration_attachment_ingestions "
            "WHERE connection_id = :c AND status = 'COMPLETED'",
            {"c": connection_id},
        )
        == 1
    )


async def test_same_message_different_connections_have_independent_claims(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings, connection_id = gmail_api

    engine = create_engine(test_database_url)
    second_connection = str(uuid.uuid4())
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO integration_connections "
                "(id, tenant_id, provider, external_mailbox_id, status, history_cursor, "
                " webhook_secret_hash) VALUES (:id, :t, 'GMAIL', :mb, 'ACTIVE', '1000', :hash)"
            ),
            {
                "id": second_connection,
                "t": seeded_user["tenant"],
                "mb": f"me-{uuid.uuid4().hex[:8]}",
                "hash": hashlib.sha256(SECRET.encode()).hexdigest(),
            },
        )
    engine.dispose()

    assert (await _notify(api, connection_id, "msg-1", "evt-conn-a")).status_code == 202
    assert (await _notify(api, second_connection, "msg-1", "evt-conn-b")).status_code == 202
    _relay(test_database_url)

    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM integration_message_claims "
            "WHERE connection_id IN (:a, :b) AND status = 'COMPLETED'",
            {"a": connection_id, "b": second_connection},
        )
        == 2
    )
    # Attachment identity is per-connection, but content dedupe yields one document.
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM integration_attachment_ingestions "
            "WHERE connection_id IN (:a, :b) AND status = 'COMPLETED'",
            {"a": connection_id, "b": second_connection},
        )
        == 2
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )


async def test_takeover_during_ingest_fences_stale_worker(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from concurrent.futures import ThreadPoolExecutor

    from apps.worker.integration_tasks import process_message
    from backend.infrastructure.integrations.gmail.client import gmail_adapter

    api, _settings, connection_id = gmail_api
    assert (await _notify(api, connection_id, "msg-1", "evt-takeover-a")).status_code == 202
    assert (await _notify(api, connection_id, "msg-1", "evt-takeover-b")).status_code == 202

    real_adapter = gmail_adapter("http://localhost:3001")

    class SlowFetchAdapter:
        def fetch_message(self, message_id: str):  # type: ignore[no-untyped-def]
            time.sleep(2.0)
            return real_adapter.fetch_message(message_id)

        def fetch_attachment(self, mid: str, aid: str) -> bytes:
            return real_adapter.fetch_attachment(mid, aid)

        def list_history_since(self, cursor: object) -> object:
            return real_adapter.list_history_since(cursor)  # type: ignore[arg-type]

        def renew_subscription(self, mailbox: str):  # type: ignore[no-untyped-def]
            return real_adapter.renew_subscription(mailbox)

    monkeypatch.setattr(
        "apps.worker.integration_tasks._adapter_for",
        lambda provider, settings: SlowFetchAdapter(),
    )

    receipts = _receipts_for(test_database_url, connection_id, "msg-1")
    assert len(receipts) == 2
    events = [_event_for(r, connection_id, "msg-1") for r in receipts]

    def run(event: dict[str, object]) -> dict[str, object]:
        return process_message.apply(args=[event]).get(timeout=60)  # type: ignore[return-value]

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(run, events[0])
        # Wait for A's claim to exist, then expire its heartbeat so B takes over.
        engine = create_engine(test_database_url)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with engine.connect() as conn:
                exists = conn.execute(
                    text(
                        "SELECT count(*) FROM integration_message_claims WHERE connection_id = :c"
                    ),
                    {"c": connection_id},
                ).scalar_one()
            if exists:
                break
            await asyncio.sleep(0.1)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE integration_message_claims SET claimed_at = now() - interval '2 minutes' "
                    "WHERE connection_id = :c"
                ),
                {"c": connection_id},
            )
        engine.dispose()

        future_b = pool.submit(run, events[1])
        result_a = future_a.result(timeout=60)
        result_b = future_b.result(timeout=60)

    # Exactly one ingestion: A (pre-takeover owner) is fenced stale,
    # B (successor) completes successfully. Both-stale or both-processed fails.
    assert result_a == {"stale": True}
    assert result_b == {"processed": True, "documents": 1}
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT claim_generation FROM integration_message_claims WHERE connection_id = :c",
            {"c": connection_id},
        )
        == 2
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT status FROM integration_message_claims WHERE connection_id = :c",
            {"c": connection_id},
        )
        == "COMPLETED"
    )
    # Attachment ledger: exactly one row, COMPLETED, linked to the one document.
    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        att = conn.execute(
            text(
                "SELECT status, document_id FROM integration_attachment_ingestions "
                "WHERE connection_id = :c"
            ),
            {"c": connection_id},
        ).one()
        doc_id = conn.execute(
            text("SELECT id FROM documents WHERE tenant_id = :t"),
            {"t": seeded_user["tenant"]},
        ).scalar_one()
    engine.dispose()
    assert att.status == "COMPLETED"
    assert str(att.document_id) == str(doc_id)
    # Both receipts converge to COMPLETED with the same document id.
    final_receipts = _receipts_for(test_database_url, connection_id, "msg-1")
    assert len(final_receipts) == 2
    assert {r["status"] for r in final_receipts} == {"COMPLETED"}
    assert all(list(r["document_ids"]) == [str(doc_id)] for r in final_receipts)  # type: ignore[arg-type]


async def test_completed_claim_cannot_be_resurrected_by_takeover(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    from apps.worker.integration_tasks import _acquire_claim

    _api, _settings, connection_id = gmail_api
    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO integration_message_claims "
                "(tenant_id, connection_id, provider_message_id, receipt_id, status, "
                " claim_token, claim_generation, document_ids, claimed_at, completed_at) "
                "VALUES (:t, :c, 'msg-1', :r, 'COMPLETED', 'old-token', 3, "
                " CAST(:ids AS jsonb), now() - interval '2 minutes', now())"
            ),
            {
                "t": seeded_user["tenant"],
                "c": connection_id,
                "r": str(uuid.uuid4()),
                "ids": json.dumps([str(uuid.uuid4())]),
            },
        )
    try:
        kind, handle, doc_ids, _err = _acquire_claim(
            engine,
            tenant_id=seeded_user["tenant"],
            connection_id=connection_id,
            provider_message_id="msg-1",
            receipt_id=str(uuid.uuid4()),
        )
    finally:
        engine.dispose()

    assert kind == "completed"
    assert handle is None
    assert len(doc_ids) == 1

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT status, claim_generation FROM integration_message_claims "
                "WHERE connection_id = :c"
            ),
            {"c": connection_id},
        ).one()
    engine.dispose()
    assert (row.status, row.claim_generation) == ("COMPLETED", 3)


async def test_unscoped_multi_attachment_ingest_sets_context_each_round(
    app_settings: object,
    seeded_user: dict[str, str],
    tmp_path: Path,
) -> None:
    from backend.application.services import integrations as integration_service
    from backend.application.services.scanning import NoOpMalwareScanner
    from backend.domain.integrations.events import Attachment
    from backend.infrastructure.database.session import session_factory
    from backend.infrastructure.storage import LocalFileStorage

    attachments = [
        Attachment(filename="one.pdf", data=b"%PDF-1.7\none\n", attachment_id="part-0"),
        Attachment(filename="two.pdf", data=b"%PDF-1.7\ntwo\n", attachment_id="part-1"),
    ]
    async with session_factory()() as session:
        documents = await integration_service.ingest_attachments(
            session,
            storage=LocalFileStorage(tmp_path / "storage"),
            scanner=NoOpMalwareScanner(),
            tenant_id=uuid.UUID(seeded_user["tenant"]),
            client_id=uuid.UUID(seeded_user["client"]),
            sender_email="billing@acme.example",
            attachments=attachments,
            source_channel="EMAIL",
            max_bytes=10_000_000,
        )
    assert len(documents) == 2
    assert documents[0]["id"] != documents[1]["id"]


async def test_unresolved_then_client_created_ingests_on_redelivery(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    api, _settings, connection_id = gmail_api

    assert (await _notify(api, connection_id, "msg-unknown", "evt-unresolved-1")).status_code == 202
    _relay(test_database_url)
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 0
    )

    # Client onboards after the email arrived; redelivery now resolves.
    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE clients SET email = 'stranger@example.com' WHERE id = :cid"),
            {"cid": seeded_user["client"]},
        )
    engine.dispose()

    assert (await _notify(api, connection_id, "msg-unknown", "evt-unresolved-2")).status_code == 202
    _relay(test_database_url)

    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t AND source_channel = 'EMAIL'",
            {"t": seeded_user["tenant"]},
        )
        == 1
    )


async def test_receipt_message_mismatch_is_rejected_before_fetch(
    gmail_api: tuple[AsyncClient, Settings, str],
    seeded_user: dict[str, str],
    test_database_url: URL,
    eager: None,
) -> None:
    from apps.worker.integration_tasks import process_message

    api, _settings, connection_id = gmail_api
    assert (await _notify(api, connection_id, "msg-1", "evt-mismatch")).status_code == 202

    receipts = _receipts_for(test_database_url, connection_id, "msg-1")
    tampered = _event_for(receipts[0], connection_id, "msg-unknown")

    result = process_message.apply(args=[tampered]).get(timeout=30)

    assert result == {"mismatch": True}
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM documents WHERE tenant_id = :t",
            {"t": seeded_user["tenant"]},
        )
        == 0
    )
    assert (
        _scalar(
            test_database_url,
            "SELECT count(*) FROM integration_message_claims WHERE connection_id = :c",
            {"c": connection_id},
        )
        == 0
    )
