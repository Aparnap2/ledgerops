"""Email integrations: webhook auth/dedupe, ingestion, reconciliation, DLQ."""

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
