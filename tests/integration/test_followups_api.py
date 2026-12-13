"""Follow-ups API (T-4.7, SOP-007).

The lifecycle runs through the API as the seeded owner; documents backing
closure/evidence are seeded through the owner engine (document rows only —
the follow-up and evidence FKs need real ``documents`` rows). A
BOOKKEEPER member is added in the ``firm`` fixture (same pattern as
``test_checklists_api``) to exercise the APPROVE_DOCUMENTS guard.
Cross-tenant rows are seeded under a throwaway tenant and removed in a
``finally`` block inside the test that creates them.
"""

import hashlib
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from apps.api.routes import followups as followups_routes
from backend.application.security.passwords import hash_password
from backend.domain.followups.adapter import StubEmailAdapter

pytestmark = pytest.mark.integration


def _owner_execute(database_url: URL, sql: str, params: dict[str, Any] | None = None) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(sql), params or {})
    finally:
        engine.dispose()


def _owner_rows(database_url: URL, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
    finally:
        engine.dispose()
    return [dict(row) for row in rows]


@pytest.fixture()
def firm(seeded_user: dict[str, str], test_database_url: URL) -> Iterator[dict[str, Any]]:
    """The seeded owner plus a BOOKKEEPER member with a known password."""
    bookkeeper_id = str(uuid.uuid4())
    bookkeeper_email = f"bookkeeper-{uuid.uuid4().hex[:8]}@example.com"
    bookkeeper_password = "bookkeeper password correct"
    _owner_execute(
        test_database_url,
        "INSERT INTO users (id, email, full_name, password_hash) "
        "VALUES (:id, :email, 'Bookkeeper', :hash)",
        {
            "id": bookkeeper_id,
            "email": bookkeeper_email,
            "hash": hash_password(bookkeeper_password),
        },
    )
    _owner_execute(
        test_database_url,
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'BOOKKEEPER')",
        {"t": seeded_user["tenant"], "u": bookkeeper_id},
    )
    info: dict[str, Any] = {
        **seeded_user,
        "bookkeeper_id": bookkeeper_id,
        "bookkeeper_email": bookkeeper_email,
        "bookkeeper_password": bookkeeper_password,
    }
    yield info
    tenant = seeded_user["tenant"]
    _owner_execute(
        test_database_url, "DELETE FROM follow_up_events WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(test_database_url, "DELETE FROM follow_ups WHERE tenant_id = :t", {"t": tenant})
    _owner_execute(
        test_database_url, "DELETE FROM checklist_evidence WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(
        test_database_url, "DELETE FROM checklist_items WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(
        test_database_url, "DELETE FROM client_checklists WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(
        test_database_url,
        "DELETE FROM checklist_template_items WHERE tenant_id = :t",
        {"t": tenant},
    )
    _owner_execute(
        test_database_url, "DELETE FROM checklist_templates WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(
        test_database_url, "DELETE FROM audit_events WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(test_database_url, "DELETE FROM documents WHERE tenant_id = :t", {"t": tenant})
    _owner_execute(
        test_database_url,
        "DELETE FROM memberships WHERE user_id = :u",
        {"u": bookkeeper_id},
    )
    _owner_execute(test_database_url, "DELETE FROM users WHERE id = :u", {"u": bookkeeper_id})


async def _login(api: AsyncClient, email: str, password: str, tenant_id: str) -> None:
    login = await api.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": tenant_id})
    assert selected.status_code == 200, selected.text


async def _as_owner(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(api, firm["email"], firm["password"], firm["tenant"])


async def _as_bookkeeper(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(api, firm["bookkeeper_email"], firm["bookkeeper_password"], firm["tenant"])


async def _create_follow_up(api: AsyncClient, client_id: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "client_id": client_id,
        "subject": "Please send the March bank statement",
        "body": "Hi, please upload the March bank statement when ready.",
        **extra,
    }
    response = await api.post("/api/follow-ups", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def _approve(api: AsyncClient, follow_up_id: str) -> dict[str, Any]:
    response = await api.post(f"/api/follow-ups/{follow_up_id}/approve")
    assert response.status_code == 200, response.text
    return response.json()


async def _send(api: AsyncClient, follow_up_id: str) -> dict[str, Any]:
    response = await api.post(f"/api/follow-ups/{follow_up_id}/send")
    assert response.status_code == 200, response.text
    return response.json()


async def _deliver(api: AsyncClient, follow_up_id: str, provider_message_id: str) -> Response:
    return await api.post(
        f"/api/follow-ups/{follow_up_id}/delivery",
        json={"provider_message_id": provider_message_id},
    )


async def _respond(
    api: AsyncClient,
    follow_up_id: str,
    provider_message_id: str,
    document_id: str | None = None,
) -> Response:
    payload: dict[str, Any] = {"provider_message_id": provider_message_id}
    if document_id is not None:
        payload["document_id"] = document_id
    return await api.post(f"/api/follow-ups/{follow_up_id}/response", json=payload)


async def _close(api: AsyncClient, follow_up_id: str, document_id: str) -> Response:
    return await api.post(
        f"/api/follow-ups/{follow_up_id}/close", json={"document_id": document_id}
    )


async def _detail(api: AsyncClient, follow_up_id: str) -> dict[str, Any]:
    response = await api.get(f"/api/follow-ups/{follow_up_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _event_types(detail: dict[str, Any]) -> list[str]:
    return [event["event_type"] for event in detail["events"]]


def _events_of_type(detail: dict[str, Any], event_type: str) -> list[dict[str, Any]]:
    return [event for event in detail["events"] if event["event_type"] == event_type]


async def _sent_follow_up(api: AsyncClient, firm: dict[str, Any]) -> dict[str, Any]:
    draft = await _create_follow_up(api, firm["client"])
    await _approve(api, draft["id"])
    return await _send(api, draft["id"])


def _seed_document(test_database_url: URL, *, tenant_id: str, client_id: str) -> str:
    document_id = str(uuid.uuid4())
    sha256 = hashlib.sha256(f"followups-api-{document_id}".encode()).hexdigest()
    _owner_execute(
        test_database_url,
        "INSERT INTO documents "
        "(id, tenant_id, client_id, status, document_type, original_filename, "
        " mime_type, storage_key, sha256, file_size_bytes) "
        "VALUES (:id, :t, :c, 'REVIEW_REQUIRED', 'BANK_STATEMENT', 'statement.pdf', "
        " 'application/pdf', :key, :sha, 1234)",
        {
            "id": document_id,
            "t": tenant_id,
            "c": client_id,
            "key": f"{tenant_id}/documents/{sha256}",
            "sha": sha256,
        },
    )
    return document_id


async def _create_and_instantiate(
    api: AsyncClient, firm: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    template_response = await api.post(
        "/api/checklists/templates",
        json={
            "name": "Monthly close",
            "items": [
                {"name": "Bank statement", "document_types": ["BANK_STATEMENT"], "required": True}
            ],
        },
    )
    assert template_response.status_code == 201, template_response.text
    template = template_response.json()
    instance_response = await api.post(
        f"/api/checklists/clients/{firm['client']}/instantiate",
        json={"template_id": template["id"]},
    )
    assert instance_response.status_code == 201, instance_response.text
    return template, instance_response.json()


def _item_by_name(detail: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in detail["items"] if item["name"] == name)


async def _get_checklist(api: AsyncClient, checklist_id: str) -> dict[str, Any]:
    response = await api.get(f"/api/checklists/{checklist_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def test_full_lifecycle_draft_to_close(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    document_id = _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"]
    )

    draft = await _create_follow_up(api_client, firm["client"])
    assert draft["status"] == "DRAFT"
    assert draft["channel"] == "EMAIL"
    assert draft["created_by"] == firm["user"]
    assert draft["approved_at"] is None
    assert draft["sent_at"] is None
    assert draft["closed_by_document_id"] is None

    listed = await api_client.get(
        "/api/follow-ups", params={"client_id": firm["client"], "status": "DRAFT"}
    )
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [draft["id"]]

    detail = await _detail(api_client, draft["id"])
    assert _event_types(detail) == ["CREATED"]

    approved = await _approve(api_client, draft["id"])
    assert approved["status"] == "APPROVED"
    assert approved["approved_by"] == firm["user"]
    assert approved["approved_at"] is not None

    sent = await _send(api_client, draft["id"])
    assert sent["status"] == "SENT"
    assert sent["sent_at"] is not None

    detail = await _detail(api_client, draft["id"])
    sent_events = _events_of_type(detail, "SENT")
    assert len(sent_events) == 1
    assert sent_events[0]["provider_message_id"] == f"stub-{draft['id']}"

    delivered = await _deliver(api_client, draft["id"], "provider-delivery-1")
    assert delivered.status_code == 200, delivered.text
    assert delivered.json()["status"] == "DELIVERED"
    assert delivered.json()["delivered_at"] is not None

    responded = await _respond(api_client, draft["id"], "provider-response-1")
    assert responded.status_code == 200, responded.text
    assert responded.json()["status"] == "RESPONDED"
    assert responded.json()["responded_at"] is not None
    assert responded.json()["closed_at"] is None
    assert responded.json()["closed_by_document_id"] is None

    closed = await _close(api_client, draft["id"], document_id)
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "CLOSED"
    assert closed.json()["closed_at"] is not None
    assert closed.json()["closed_by_document_id"] == document_id

    detail = await _detail(api_client, draft["id"])
    assert _event_types(detail) == [
        "CREATED",
        "APPROVED",
        "SENT",
        "DELIVERY_RECORDED",
        "RESPONSE_RECORDED",
        "CLOSED",
    ]

    listed_closed = await api_client.get(
        "/api/follow-ups", params={"client_id": firm["client"], "status": "CLOSED"}
    )
    assert listed_closed.status_code == 200, listed_closed.text
    assert [item["id"] for item in listed_closed.json()["items"]] == [draft["id"]]


async def test_send_before_approve_is_409(api_client: AsyncClient, firm: dict[str, Any]) -> None:
    await _as_owner(api_client, firm)
    draft = await _create_follow_up(api_client, firm["client"])

    response = await api_client.post(f"/api/follow-ups/{draft['id']}/send")
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "INVALID_TRANSITION"

    detail = await _detail(api_client, draft["id"])
    assert detail["status"] == "DRAFT"
    assert _event_types(detail) == ["CREATED"]

    approved = await _approve(api_client, draft["id"])
    assert approved["status"] == "APPROVED"
    again = await api_client.post(f"/api/follow-ups/{draft['id']}/approve")
    assert again.status_code == 409, again.text


async def test_approve_by_bookkeeper_is_403(api_client: AsyncClient, firm: dict[str, Any]) -> None:
    await _as_owner(api_client, firm)
    draft = await _create_follow_up(api_client, firm["client"])

    await _as_bookkeeper(api_client, firm)
    response = await api_client.post(f"/api/follow-ups/{draft['id']}/approve")
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"

    send = await api_client.post(f"/api/follow-ups/{draft['id']}/send")
    assert send.status_code == 403, send.text

    detail = await _detail(api_client, draft["id"])
    assert detail["status"] == "DRAFT"


async def test_duplicate_delivery_callback_is_idempotent(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    sent = await _sent_follow_up(api_client, firm)

    first = await _deliver(api_client, sent["id"], "provider-delivery-1")
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "DELIVERED"

    duplicate = await _deliver(api_client, sent["id"], "provider-delivery-1")
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json()["status"] == "DELIVERED"
    assert duplicate.json()["delivered_at"] == first.json()["delivered_at"]

    detail = await _detail(api_client, sent["id"])
    assert len(_events_of_type(detail, "DELIVERY_RECORDED")) == 1

    fresh = await _deliver(api_client, sent["id"], "provider-delivery-2")
    assert fresh.status_code == 409, fresh.text


async def test_duplicate_response_callback_cannot_double_close(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    document_id = _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"]
    )
    other_document_id = _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"]
    )
    sent = await _sent_follow_up(api_client, firm)
    delivered = await _deliver(api_client, sent["id"], "provider-delivery-1")
    assert delivered.status_code == 200, delivered.text

    responded = await _respond(api_client, sent["id"], "provider-response-1", document_id)
    assert responded.status_code == 200, responded.text
    assert responded.json()["status"] == "CLOSED"
    assert responded.json()["closed_by_document_id"] == document_id
    assert responded.json()["responded_at"] is not None
    assert responded.json()["closed_at"] is not None

    repeat = await _respond(api_client, sent["id"], "provider-response-1", document_id)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["status"] == "CLOSED"
    assert repeat.json()["closed_at"] == responded.json()["closed_at"]

    detail = await _detail(api_client, sent["id"])
    assert len(_events_of_type(detail, "RESPONSE_RECORDED")) == 1
    assert len(_events_of_type(detail, "CLOSED")) == 1

    # Re-closing with the same document is a no-op; a different one is 409.
    same = await _close(api_client, sent["id"], document_id)
    assert same.status_code == 200, same.text
    different = await _close(api_client, sent["id"], other_document_id)
    assert different.status_code == 409, different.text

    detail = await _detail(api_client, sent["id"])
    assert len(_events_of_type(detail, "CLOSED")) == 1


async def test_close_without_document_is_422(api_client: AsyncClient, firm: dict[str, Any]) -> None:
    await _as_owner(api_client, firm)
    sent = await _sent_follow_up(api_client, firm)

    missing = await api_client.post(f"/api/follow-ups/{sent['id']}/close", json={})
    assert missing.status_code == 422, missing.text
    assert missing.json()["error"]["code"] == "VALIDATION_ERROR"

    nulled = await api_client.post(
        f"/api/follow-ups/{sent['id']}/close", json={"document_id": None}
    )
    assert nulled.status_code == 422, nulled.text

    detail = await _detail(api_client, sent["id"])
    assert detail["status"] == "SENT"


async def test_close_from_draft_is_409(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    document_id = _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"]
    )
    draft = await _create_follow_up(api_client, firm["client"])

    response = await _close(api_client, draft["id"], document_id)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "INVALID_TRANSITION"

    detail = await _detail(api_client, draft["id"])
    assert detail["status"] == "DRAFT"
    assert _events_of_type(detail, "CLOSED") == []


async def test_response_with_document_links_checklist_evidence(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    _, instance = await _create_and_instantiate(api_client, firm)
    item = _item_by_name(instance, "Bank statement")
    assert item["status"] == "NOT_REQUESTED"

    draft = await _create_follow_up(
        api_client,
        firm["client"],
        checklist_id=instance["id"],
        checklist_item_id=item["id"],
    )
    await _approve(api_client, draft["id"])
    await _send(api_client, draft["id"])
    delivered = await _deliver(api_client, draft["id"], "provider-delivery-1")
    assert delivered.status_code == 200, delivered.text

    document_id = _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"]
    )
    responded = await _respond(api_client, draft["id"], "provider-response-doc-1", document_id)
    assert responded.status_code == 200, responded.text
    assert responded.json()["status"] == "CLOSED"
    assert responded.json()["closed_by_document_id"] == document_id

    checklist_detail = await _get_checklist(api_client, instance["id"])
    merged = _item_by_name(checklist_detail, "Bank statement")
    assert merged["status"] == "RECEIVED"
    assert merged["evidence_document_ids"] == [document_id]

    detail = await _detail(api_client, draft["id"])
    response_events = _events_of_type(detail, "RESPONSE_RECORDED")
    assert len(response_events) == 1
    assert response_events[0]["payload"]["document_id"] == document_id
    assert len(_events_of_type(detail, "CLOSED")) == 1


async def test_create_unknown_client_and_mismatched_checklist(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)

    unknown_client = await api_client.post(
        "/api/follow-ups",
        json={"client_id": str(uuid.uuid4()), "subject": "Hi", "body": "Please upload."},
    )
    assert unknown_client.status_code == 404, unknown_client.text

    _, instance = await _create_and_instantiate(api_client, firm)
    other_client_response = await api_client.post("/api/clients", json={"legal_name": "Other Co"})
    assert other_client_response.status_code == 201, other_client_response.text
    other_client_id = other_client_response.json()["id"]

    mismatched = await api_client.post(
        "/api/follow-ups",
        json={
            "client_id": other_client_id,
            "checklist_id": instance["id"],
            "subject": "Hi",
            "body": "Please upload.",
        },
    )
    assert mismatched.status_code == 422, mismatched.text

    unknown_item = await api_client.post(
        "/api/follow-ups",
        json={
            "client_id": firm["client"],
            "checklist_id": instance["id"],
            "checklist_item_id": str(uuid.uuid4()),
            "subject": "Hi",
            "body": "Please upload.",
        },
    )
    assert unknown_item.status_code == 404, unknown_item.text


async def test_cross_tenant_follow_up_and_document_are_404(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    sent = await _sent_follow_up(api_client, firm)

    other_tenant = str(uuid.uuid4())
    other_client = str(uuid.uuid4())
    other_follow_up_id = str(uuid.uuid4())
    other_document: str | None = None
    try:
        engine = create_engine(test_database_url)
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("INSERT INTO tenants (id, name, slug) VALUES (:id, 'Other', :slug)"),
                    {"id": other_tenant, "slug": f"other-{other_tenant[:8]}"},
                )
                conn.execute(
                    text(
                        "INSERT INTO clients (id, tenant_id, legal_name) "
                        "VALUES (:id, :t, 'Other Client')"
                    ),
                    {"id": other_client, "t": other_tenant},
                )
                conn.execute(
                    text(
                        "INSERT INTO follow_ups (id, tenant_id, client_id, subject, body) "
                        "VALUES (:id, :t, :c, 'Other subject', 'Other body')"
                    ),
                    {"id": other_follow_up_id, "t": other_tenant, "c": other_client},
                )
        finally:
            engine.dispose()
        other_document = _seed_document(
            test_database_url, tenant_id=other_tenant, client_id=other_client
        )

        detail = await api_client.get(f"/api/follow-ups/{other_follow_up_id}")
        assert detail.status_code == 404, detail.text

        approve = await api_client.post(f"/api/follow-ups/{other_follow_up_id}/approve")
        assert approve.status_code == 404, approve.text

        delivery = await _deliver(api_client, other_follow_up_id, "provider-delivery-x")
        assert delivery.status_code == 404, delivery.text

        created = await api_client.post(
            "/api/follow-ups",
            json={"client_id": other_client, "subject": "Hi", "body": "Body"},
        )
        assert created.status_code == 404, created.text

        assert other_document is not None
        closed = await _close(api_client, sent["id"], other_document)
        assert closed.status_code == 404, closed.text
    finally:
        _owner_execute(
            test_database_url,
            "DELETE FROM follow_up_events WHERE tenant_id = :t",
            {"t": other_tenant},
        )
        _owner_execute(
            test_database_url, "DELETE FROM follow_ups WHERE tenant_id = :t", {"t": other_tenant}
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM audit_events WHERE tenant_id = :t",
            {"t": other_tenant},
        )
        _owner_execute(
            test_database_url, "DELETE FROM documents WHERE tenant_id = :t", {"t": other_tenant}
        )
        _owner_execute(
            test_database_url, "DELETE FROM clients WHERE tenant_id = :t", {"t": other_tenant}
        )
        _owner_execute(test_database_url, "DELETE FROM tenants WHERE id = :t", {"t": other_tenant})


async def test_adapter_failure_is_502_and_retry_succeeds(
    api_client: AsyncClient,
    firm: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _as_owner(api_client, firm)
    draft = await _create_follow_up(api_client, firm["client"])
    await _approve(api_client, draft["id"])

    monkeypatch.setattr(followups_routes, "StubEmailAdapter", lambda: StubEmailAdapter(fail=True))
    failed = await api_client.post(f"/api/follow-ups/{draft['id']}/send")
    assert failed.status_code == 502, failed.text
    assert failed.json()["error"]["code"] == "EMAIL_SEND_FAILED"

    detail = await _detail(api_client, draft["id"])
    assert detail["status"] == "SEND_FAILED"
    assert _event_types(detail) == ["CREATED", "APPROVED", "SEND_FAILED"]

    monkeypatch.setattr(followups_routes, "StubEmailAdapter", StubEmailAdapter)
    sent = await _send(api_client, draft["id"])
    assert sent["status"] == "SENT"

    detail = await _detail(api_client, draft["id"])
    sent_events = _events_of_type(detail, "SENT")
    assert len(sent_events) == 1
    assert sent_events[0]["provider_message_id"] == f"stub-{draft['id']}-2"


async def test_audit_rows_for_created_approved_sent_closed(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    document_id = _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"]
    )
    sent = await _sent_follow_up(api_client, firm)
    closed = await _close(api_client, sent["id"], document_id)
    assert closed.status_code == 200, closed.text

    for action in ("followup.created", "followup.approved", "followup.sent", "followup.closed"):
        rows = _owner_rows(
            test_database_url,
            "SELECT action, after_data FROM audit_events WHERE tenant_id = :t "
            "AND action = :action AND resource_id = :rid",
            {"t": firm["tenant"], "action": action, "rid": sent["id"]},
        )
        assert len(rows) == 1, f"expected one {action} audit row, got {rows}"

    sent_rows = _owner_rows(
        test_database_url,
        "SELECT after_data FROM audit_events WHERE tenant_id = :t "
        "AND action = 'followup.sent' AND resource_id = :rid",
        {"t": firm["tenant"], "rid": sent["id"]},
    )
    assert sent_rows[0]["after_data"]["provider_message_id"] == f"stub-{sent['id']}"

    closed_rows = _owner_rows(
        test_database_url,
        "SELECT after_data FROM audit_events WHERE tenant_id = :t "
        "AND action = 'followup.closed' AND resource_id = :rid",
        {"t": firm["tenant"], "rid": sent["id"]},
    )
    assert closed_rows[0]["after_data"]["closed_by_document_id"] == document_id
