"""Checklists API (T-4.6, FR-013).

Templates and instances are created through the API as the seeded owner;
documents backing evidence links are seeded through the owner engine
(document rows only — the checklist FK needs a real ``documents`` row).
A BOOKKEEPER member is added in the ``firm`` fixture (same pattern as
``test_exceptions_api``) to exercise the APPROVE_DOCUMENTS waiver guard.
Cross-tenant rows are seeded under a throwaway tenant and removed in a
``finally`` block inside the test that creates them.
"""

import hashlib
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from backend.application.security.passwords import hash_password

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


async def _create_template(
    api: AsyncClient,
    *,
    name: str = "Monthly close",
    items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if items is None:
        items = [
            {"name": "Bank statement", "document_types": ["BANK_STATEMENT"], "required": True},
            {
                "name": "Purchase invoice",
                "document_types": ["PURCHASE_INVOICE", "RECEIPT"],
                "required": True,
            },
            {"name": "Optional memo", "document_types": ["OTHER"], "required": False},
        ]
    response = await api.post("/api/checklists/templates", json={"name": name, "items": items})
    assert response.status_code == 201, response.text
    return response.json()


async def _instantiate(
    api: AsyncClient, client_id: str, template_id: str, period_id: str | None = None
) -> Any:
    payload: dict[str, Any] = {"template_id": template_id}
    if period_id is not None:
        payload["period_id"] = period_id
    return await api.post(f"/api/checklists/clients/{client_id}/instantiate", json=payload)


async def _create_and_instantiate(
    api: AsyncClient, firm: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    template = await _create_template(api)
    response = await _instantiate(api, firm["client"], template["id"])
    assert response.status_code == 201, response.text
    return template, response.json()


async def _get_checklist(api: AsyncClient, checklist_id: str) -> dict[str, Any]:
    response = await api.get(f"/api/checklists/{checklist_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _item_by_name(detail: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in detail["items"] if item["name"] == name)


def _seed_document(test_database_url: URL, *, tenant_id: str, client_id: str) -> str:
    document_id = str(uuid.uuid4())
    sha256 = hashlib.sha256(f"checklists-api-{document_id}".encode()).hexdigest()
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


async def test_create_template_detail_and_list(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    template = await _create_template(api_client)

    assert template["name"] == "Monthly close"
    assert template["is_default"] is False
    items = template["items"]
    assert [item["name"] for item in items] == [
        "Bank statement",
        "Purchase invoice",
        "Optional memo",
    ]
    assert [item["sequence"] for item in items] == [0, 1, 2]
    assert items[0]["required"] is True
    assert items[1]["document_types"] == ["PURCHASE_INVOICE", "RECEIPT"]
    assert items[2]["required"] is False

    detail = await api_client.get(f"/api/checklists/templates/{template['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == template["id"]
    assert detail.json()["items"][0]["name"] == "Bank statement"

    listed = await api_client.get("/api/checklists/templates")
    assert listed.status_code == 200, listed.text
    assert template["id"] in [item["id"] for item in listed.json()["items"]]


async def test_create_template_with_invalid_document_type_is_422(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)

    response = await api_client.post(
        "/api/checklists/templates",
        json={
            "name": "Bad types",
            "items": [{"name": "Thing", "document_types": ["NOT_A_TYPE"]}],
        },
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_create_template_by_bookkeeper_is_403(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_bookkeeper(api_client, firm)

    response = await api_client.post(
        "/api/checklists/templates",
        json={"name": "Nope", "items": [{"name": "Thing", "document_types": ["OTHER"]}]},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_instantiate_is_idempotent_and_reports_missing_mandatory(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    template = await _create_template(api_client)

    created = await _instantiate(api_client, firm["client"], template["id"])
    assert created.status_code == 201, created.text
    instance = created.json()
    assert instance["client_id"] == firm["client"]
    assert instance["period_id"] is None
    assert instance["template_id"] == template["id"]
    assert len(instance["items"]) == 3
    assert {item["status"] for item in instance["items"]} == {"NOT_REQUESTED"}

    readiness = instance["readiness"]
    assert readiness["mandatory_total"] == 2
    assert readiness["mandatory_satisfied"] == 0
    assert readiness["waived_count"] == 0
    assert readiness["percent_satisfied"] == 0.0
    assert {missing["name"] for missing in readiness["mandatory_missing"]} == {
        "Bank statement",
        "Purchase invoice",
    }

    again = await _instantiate(api_client, firm["client"], template["id"])
    assert again.status_code == 200, again.text
    assert again.json()["id"] == instance["id"]

    listed = await api_client.get("/api/checklists", params={"client_id": firm["client"]})
    assert listed.status_code == 200, listed.text
    listed_ids = [item["id"] for item in listed.json()["items"]]
    assert listed_ids == [instance["id"]]


async def test_instantiate_with_period_and_other_clients_period_is_404(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    template = await _create_template(api_client)

    period = await api_client.post(
        f"/api/clients/{firm['client']}/periods",
        json={"period_start": "2026-01-01", "period_end": "2026-01-31"},
    )
    assert period.status_code == 201, period.text
    period_id = period.json()["id"]

    created = await _instantiate(api_client, firm["client"], template["id"], period_id)
    assert created.status_code == 201, created.text
    assert created.json()["period_id"] == period_id

    other_client = await api_client.post("/api/clients", json={"legal_name": "Other Co"})
    assert other_client.status_code == 201, other_client.text
    other_period = await api_client.post(
        f"/api/clients/{other_client.json()['id']}/periods",
        json={"period_start": "2026-02-01", "period_end": "2026-02-28"},
    )
    assert other_period.status_code == 201, other_period.text

    wrong_period = await _instantiate(
        api_client, firm["client"], template["id"], other_period.json()["id"]
    )
    assert wrong_period.status_code == 404, wrong_period.text

    unknown = await _instantiate(api_client, firm["client"], str(uuid.uuid4()))
    assert unknown.status_code == 404, unknown.text


async def test_patch_received_and_accepted_update_readiness_and_stamps(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    _, instance = await _create_and_instantiate(api_client, firm)
    bank = _item_by_name(instance, "Bank statement")
    invoice = _item_by_name(instance, "Purchase invoice")

    received = await api_client.patch(
        f"/api/checklists/{instance['id']}/items/{bank['id']}",
        json={"status": "RECEIVED"},
    )
    assert received.status_code == 200, received.text
    assert received.json()["status"] == "RECEIVED"
    assert received.json()["name"] == "Bank statement"

    detail = await _get_checklist(api_client, instance["id"])
    readiness = detail["readiness"]
    assert readiness["mandatory_satisfied"] == 1
    assert readiness["percent_satisfied"] == 0.5
    assert [m["name"] for m in readiness["mandatory_missing"]] == ["Purchase invoice"]

    accepted = await api_client.patch(
        f"/api/checklists/{instance['id']}/items/{invoice['id']}",
        json={"status": "ACCEPTED"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["reviewed_by"] == firm["user"]
    assert accepted.json()["reviewed_at"] is not None

    detail = await _get_checklist(api_client, instance["id"])
    assert detail["readiness"]["mandatory_satisfied"] == 2
    assert detail["readiness"]["percent_satisfied"] == 1.0
    assert detail["readiness"]["mandatory_missing"] == []


async def test_waived_without_reason_is_422(api_client: AsyncClient, firm: dict[str, Any]) -> None:
    await _as_owner(api_client, firm)
    _, instance = await _create_and_instantiate(api_client, firm)
    item = _item_by_name(instance, "Bank statement")

    missing = await api_client.patch(
        f"/api/checklists/{instance['id']}/items/{item['id']}",
        json={"status": "WAIVED"},
    )
    assert missing.status_code == 422, missing.text

    blank = await api_client.patch(
        f"/api/checklists/{instance['id']}/items/{item['id']}",
        json={"status": "WAIVED", "waive_reason": "   "},
    )
    assert blank.status_code == 422, blank.text

    detail = await _get_checklist(api_client, instance["id"])
    assert _item_by_name(detail, "Bank statement")["status"] == "NOT_REQUESTED"


async def test_waived_by_bookkeeper_is_403(api_client: AsyncClient, firm: dict[str, Any]) -> None:
    await _as_owner(api_client, firm)
    _, instance = await _create_and_instantiate(api_client, firm)
    item = _item_by_name(instance, "Purchase invoice")

    await _as_bookkeeper(api_client, firm)
    response = await api_client.patch(
        f"/api/checklists/{instance['id']}/items/{item['id']}",
        json={"status": "WAIVED", "waive_reason": "no longer needed"},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"

    # The bookkeeper may still do ordinary review work (RECEIVED).
    received = await api_client.patch(
        f"/api/checklists/{instance['id']}/items/{item['id']}",
        json={"status": "RECEIVED"},
    )
    assert received.status_code == 200, received.text


async def test_waived_by_owner_with_reason_counts_satisfied(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    _, instance = await _create_and_instantiate(api_client, firm)
    item = _item_by_name(instance, "Bank statement")

    waived = await api_client.patch(
        f"/api/checklists/{instance['id']}/items/{item['id']}",
        json={"status": "WAIVED", "waive_reason": "client confirmed nil activity"},
    )
    assert waived.status_code == 200, waived.text
    body = waived.json()
    assert body["status"] == "WAIVED"
    assert body["waived_reason"] == "client confirmed nil activity"
    assert body["reviewed_by"] == firm["user"]
    assert body["reviewed_at"] is not None

    detail = await _get_checklist(api_client, instance["id"])
    readiness = detail["readiness"]
    assert readiness["mandatory_satisfied"] == 1
    assert readiness["waived_count"] == 1
    assert readiness["percent_satisfied"] == 0.5
    assert [m["name"] for m in readiness["mandatory_missing"]] == ["Purchase invoice"]


async def test_readiness_percent_is_null_without_mandatory_items(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    template = await _create_template(
        api_client,
        name="Optional only",
        items=[{"name": "Memo", "document_types": ["OTHER"], "required": False}],
    )
    created = await _instantiate(api_client, firm["client"], template["id"])
    assert created.status_code == 201, created.text

    readiness = created.json()["readiness"]
    assert readiness["mandatory_total"] == 0
    assert readiness["mandatory_satisfied"] == 0
    assert readiness["mandatory_missing"] == []
    assert readiness["percent_satisfied"] is None


async def test_evidence_link_flips_status_and_is_idempotent(
    api_client: AsyncClient,
    firm: dict[str, Any],
    test_database_url: URL,
) -> None:
    await _as_owner(api_client, firm)
    _, instance = await _create_and_instantiate(api_client, firm)
    item = _item_by_name(instance, "Bank statement")
    document_id = _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"]
    )

    unknown = await api_client.post(
        f"/api/checklists/{instance['id']}/items/{item['id']}/evidence",
        json={"document_id": str(uuid.uuid4())},
    )
    assert unknown.status_code == 404, unknown.text

    linked = await api_client.post(
        f"/api/checklists/{instance['id']}/items/{item['id']}/evidence",
        json={"document_id": document_id},
    )
    assert linked.status_code == 201, linked.text
    evidence = linked.json()
    assert evidence["document_id"] == document_id
    assert evidence["checklist_item_id"] == item["id"]
    assert evidence["item_status"] == "RECEIVED"

    detail = await _get_checklist(api_client, instance["id"])
    merged = _item_by_name(detail, "Bank statement")
    assert merged["status"] == "RECEIVED"
    assert merged["evidence_document_ids"] == [document_id]
    assert detail["readiness"]["mandatory_satisfied"] == 1

    relinked = await api_client.post(
        f"/api/checklists/{instance['id']}/items/{item['id']}/evidence",
        json={"document_id": document_id},
    )
    assert relinked.status_code == 200, relinked.text
    assert relinked.json()["id"] == evidence["id"]


async def test_evidence_delete_and_cross_checklist_404(
    api_client: AsyncClient,
    firm: dict[str, Any],
    test_database_url: URL,
) -> None:
    await _as_owner(api_client, firm)
    _, instance = await _create_and_instantiate(api_client, firm)
    item = _item_by_name(instance, "Bank statement")
    document_id = _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"]
    )
    linked = await api_client.post(
        f"/api/checklists/{instance['id']}/items/{item['id']}/evidence",
        json={"document_id": document_id},
    )
    assert linked.status_code == 201, linked.text
    evidence_id = linked.json()["id"]

    # A second instance: the evidence link does not exist under its item.
    second_template = await _create_template(api_client, name="Second")
    second = await _instantiate(api_client, firm["client"], second_template["id"])
    assert second.status_code == 201, second.text
    second_item = second.json()["items"][0]
    cross = await api_client.delete(
        f"/api/checklists/{second.json()['id']}/items/{second_item['id']}/evidence/{evidence_id}"
    )
    assert cross.status_code == 404, cross.text

    removed = await api_client.delete(
        f"/api/checklists/{instance['id']}/items/{item['id']}/evidence/{evidence_id}"
    )
    assert removed.status_code == 204, removed.text

    detail = await _get_checklist(api_client, instance["id"])
    assert _item_by_name(detail, "Bank statement")["evidence_document_ids"] == []

    again = await api_client.delete(
        f"/api/checklists/{instance['id']}/items/{item['id']}/evidence/{evidence_id}"
    )
    assert again.status_code == 404, again.text


async def test_cross_tenant_ids_are_404(
    api_client: AsyncClient,
    firm: dict[str, Any],
    test_database_url: URL,
) -> None:
    await _as_owner(api_client, firm)
    _, instance = await _create_and_instantiate(api_client, firm)
    own_item = _item_by_name(instance, "Bank statement")

    other_tenant = str(uuid.uuid4())
    other_client = str(uuid.uuid4())
    other_template = str(uuid.uuid4())
    other_checklist = str(uuid.uuid4())
    other_document: str | None = None  # seeded below, after tenant/client rows exist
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
                        "INSERT INTO checklist_templates (id, tenant_id, name) "
                        "VALUES (:id, :t, 'Other template')"
                    ),
                    {"id": other_template, "t": other_tenant},
                )
                conn.execute(
                    text(
                        "INSERT INTO client_checklists (id, tenant_id, client_id, template_id) "
                        "VALUES (:id, :t, :c, :template)"
                    ),
                    {
                        "id": other_checklist,
                        "t": other_tenant,
                        "c": other_client,
                        "template": other_template,
                    },
                )
        finally:
            engine.dispose()
        other_document = _seed_document(
            test_database_url, tenant_id=other_tenant, client_id=other_client
        )

        template_detail = await api_client.get(f"/api/checklists/templates/{other_template}")
        assert template_detail.status_code == 404, template_detail.text

        instantiate = await _instantiate(api_client, firm["client"], other_template)
        assert instantiate.status_code == 404, instantiate.text

        checklist_detail = await api_client.get(f"/api/checklists/{other_checklist}")
        assert checklist_detail.status_code == 404, checklist_detail.text

        patch = await api_client.patch(
            f"/api/checklists/{other_checklist}/items/{own_item['id']}",
            json={"status": "RECEIVED"},
        )
        assert patch.status_code == 404, patch.text

        evidence = await api_client.post(
            f"/api/checklists/{instance['id']}/items/{own_item['id']}/evidence",
            json={"document_id": other_document},
        )
        assert evidence.status_code == 404, evidence.text
    finally:
        _owner_execute(
            test_database_url, "DELETE FROM audit_events WHERE tenant_id = :t", {"t": other_tenant}
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM checklist_items WHERE tenant_id = :t",
            {"t": other_tenant},
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM client_checklists WHERE tenant_id = :t",
            {"t": other_tenant},
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM checklist_template_items WHERE tenant_id = :t",
            {"t": other_tenant},
        )
        _owner_execute(
            test_database_url,
            "DELETE FROM checklist_templates WHERE tenant_id = :t",
            {"t": other_tenant},
        )
        _owner_execute(
            test_database_url, "DELETE FROM documents WHERE tenant_id = :t", {"t": other_tenant}
        )
        _owner_execute(
            test_database_url, "DELETE FROM clients WHERE tenant_id = :t", {"t": other_tenant}
        )
        _owner_execute(test_database_url, "DELETE FROM tenants WHERE id = :t", {"t": other_tenant})


async def test_audit_rows_exist_for_template_item_and_evidence(
    api_client: AsyncClient,
    firm: dict[str, Any],
    test_database_url: URL,
) -> None:
    await _as_owner(api_client, firm)
    template, instance = await _create_and_instantiate(api_client, firm)
    item = _item_by_name(instance, "Bank statement")

    patched = await api_client.patch(
        f"/api/checklists/{instance['id']}/items/{item['id']}",
        json={"status": "RECEIVED"},
    )
    assert patched.status_code == 200, patched.text

    document_id = _seed_document(
        test_database_url, tenant_id=firm["tenant"], client_id=firm["client"]
    )
    linked = await api_client.post(
        f"/api/checklists/{instance['id']}/items/{item['id']}/evidence",
        json={"document_id": document_id},
    )
    assert linked.status_code == 201, linked.text

    created_rows = _owner_rows(
        test_database_url,
        "SELECT action FROM audit_events WHERE tenant_id = :t AND action = :action "
        "AND resource_id = :rid",
        {"t": firm["tenant"], "action": "checklist.template_created", "rid": template["id"]},
    )
    assert created_rows, "template_created audit row missing"

    changed_rows = _owner_rows(
        test_database_url,
        "SELECT before_data, after_data FROM audit_events WHERE tenant_id = :t "
        "AND action = :action AND resource_id = :rid",
        {
            "t": firm["tenant"],
            "action": "checklist.item_status_changed",
            "rid": item["id"],
        },
    )
    assert changed_rows, "item_status_changed audit row missing"
    assert changed_rows[0]["before_data"]["status"] == "NOT_REQUESTED"
    assert changed_rows[0]["after_data"]["status"] == "RECEIVED"

    linked_rows = _owner_rows(
        test_database_url,
        "SELECT action, after_data FROM audit_events WHERE tenant_id = :t "
        "AND action = :action AND resource_id = :rid",
        {
            "t": firm["tenant"],
            "action": "checklist.evidence_linked",
            "rid": linked.json()["id"],
        },
    )
    assert linked_rows, "evidence_linked audit row missing"
    assert linked_rows[0]["after_data"]["document_id"] == document_id
