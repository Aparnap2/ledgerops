"""Clients and accounting periods over the real API and application role."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

pytestmark = pytest.mark.integration


def _owner_engine(database_url: URL):
    return create_engine(database_url)


def _audit_rows(database_url: URL, tenant_id: str, action: str) -> list[dict[str, Any]]:
    engine = _owner_engine(database_url)
    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT resource_id, actor_id, before_data, after_data "
                    "FROM audit_events WHERE tenant_id = :t AND action = :a ORDER BY created_at"
                ),
                {"t": tenant_id, "a": action},
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(row) for row in rows]


def _set_membership_role(database_url: URL, *, tenant_id: str, user_id: str, role: str) -> None:
    engine = _owner_engine(database_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE memberships SET role = :role "
                "WHERE tenant_id = :tenant_id AND user_id = :user_id"
            ),
            {"role": role, "tenant_id": tenant_id, "user_id": user_id},
        )
    engine.dispose()


async def _enter_firm(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    login = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    assert selected.status_code == 200, selected.text


def _client_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "legal_name": "Beta Trading Pvt Ltd",
        "display_name": "Beta Trading",
        "gstin": "27ABCDE1234F1Z5",
        "email": "accounts@beta.example",
    }
    body.update(overrides)
    return body


async def test_create_client_writes_row_and_audit(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_client, seeded_user)

    response = await api_client.post("/api/clients", json=_client_body())
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["legal_name"] == "Beta Trading Pvt Ltd"
    assert created["status"] == "ACTIVE"
    assert created["metadata"] == {}

    fetched = await api_client.get(f"/api/clients/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == created["id"]

    events = _audit_rows(test_database_url, seeded_user["tenant"], "client.created")
    assert len(events) == 1
    assert str(events[0]["resource_id"]) == created["id"]
    assert str(events[0]["actor_id"]) == seeded_user["user"]
    assert events[0]["after_data"]["legal_name"] == "Beta Trading Pvt Ltd"


async def test_list_is_paginated_and_cursor_is_stable(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)
    for index in range(3):
        created = await api_client.post(
            "/api/clients", json=_client_body(legal_name=f"Paged {index}")
        )
        assert created.status_code == 201, created.text

    first = await api_client.get("/api/clients", params={"limit": 2})
    assert first.status_code == 200, first.text
    page_one = first.json()
    assert len(page_one["items"]) == 2
    assert page_one["next_cursor"] is not None

    second = await api_client.get(
        "/api/clients", params={"limit": 2, "cursor": page_one["next_cursor"]}
    )
    page_two = second.json()
    assert len(page_two["items"]) == 2
    assert page_two["next_cursor"] is None

    ids = {item["id"] for item in page_one["items"]} | {item["id"] for item in page_two["items"]}
    assert len(ids) == 4  # the seeded client plus the three created here


async def test_invalid_cursor_is_rejected(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)

    response = await api_client.get("/api/clients", params={"cursor": "not-a-cursor"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_CURSOR"


async def test_patch_updates_and_records_before_and_after(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_client, seeded_user)
    created = (await api_client.post("/api/clients", json=_client_body())).json()

    patched = await api_client.patch(
        f"/api/clients/{created['id']}",
        json={"display_name": "Beta Global", "status": "INACTIVE"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["display_name"] == "Beta Global"
    assert patched.json()["status"] == "INACTIVE"

    events = _audit_rows(test_database_url, seeded_user["tenant"], "client.updated")
    assert len(events) == 1
    assert events[0]["before_data"]["display_name"] == "Beta Trading"
    assert events[0]["after_data"]["display_name"] == "Beta Global"


async def test_patch_with_no_fields_is_a_noop(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_client, seeded_user)
    created = (await api_client.post("/api/clients", json=_client_body())).json()

    response = await api_client.patch(f"/api/clients/{created['id']}", json={})
    assert response.status_code == 200
    assert response.json()["display_name"] == created["display_name"]
    assert _audit_rows(test_database_url, seeded_user["tenant"], "client.updated") == []


async def test_delete_client_and_reject_delete_when_periods_exist(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)

    disposable = (await api_client.post("/api/clients", json=_client_body())).json()
    deleted = await api_client.delete(f"/api/clients/{disposable['id']}")
    assert deleted.status_code == 204
    assert (await api_client.get(f"/api/clients/{disposable['id']}")).status_code == 404

    used = (await api_client.post("/api/clients", json=_client_body(legal_name="Used Ltd"))).json()
    period = await api_client.post(
        f"/api/clients/{used['id']}/periods",
        json={"period_start": "2026-04-01", "period_end": "2026-06-30"},
    )
    assert period.status_code == 201, period.text

    blocked = await api_client.delete(f"/api/clients/{used['id']}")
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "CLIENT_IN_USE"


async def test_another_tenants_client_is_a_404(
    api_client: AsyncClient,
    seeded_user: dict[str, str],
    seeded_tenants: dict[str, str],
) -> None:
    await _enter_firm(api_client, seeded_user)
    other_client = seeded_tenants["client_b"]

    assert (await api_client.get(f"/api/clients/{other_client}")).status_code == 404
    patched = await api_client.patch(f"/api/clients/{other_client}", json={"display_name": "X"})
    assert patched.status_code == 404
    assert (await api_client.delete(f"/api/clients/{other_client}")).status_code == 404
    # Existence is not leaked.
    assert other_client not in patched.text


async def test_bookkeeper_can_read_but_not_create(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_client, seeded_user)
    _set_membership_role(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="BOOKKEEPER",
    )

    assert (await api_client.get("/api/clients")).status_code == 200
    forbidden = await api_client.post("/api/clients", json=_client_body())
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"


async def test_client_user_cannot_list_clients(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_client, seeded_user)
    _set_membership_role(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="CLIENT_USER",
    )

    response = await api_client.get("/api/clients")
    assert response.status_code == 403


async def test_idempotent_create_replays_and_makes_one_row(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_client, seeded_user)
    headers = {"Idempotency-Key": f"create-{uuid.uuid4().hex}"}
    body = _client_body(legal_name="Idempotent Ltd")

    first = await api_client.post("/api/clients", json=body, headers=headers)
    second = await api_client.post("/api/clients", json=body, headers=headers)

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["id"] == second.json()["id"]

    engine = _owner_engine(test_database_url)
    with engine.connect() as conn:
        count = conn.execute(
            text(
                "SELECT count(*) FROM clients "
                "WHERE tenant_id = :t AND legal_name = 'Idempotent Ltd'"
            ),
            {"t": seeded_user["tenant"]},
        ).scalar_one()
    engine.dispose()
    assert count == 1

    reused = await api_client.post(
        "/api/clients", json=body | {"email": "other@beta.example"}, headers=headers
    )
    assert reused.status_code == 409
    assert reused.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


async def test_periods_create_list_and_conflict(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)
    client = (await api_client.post("/api/clients", json=_client_body())).json()

    created = await api_client.post(
        f"/api/clients/{client['id']}/periods",
        json={"period_start": "2026-04-01", "period_end": "2026-06-30"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "OPEN"

    duplicate = await api_client.post(
        f"/api/clients/{client['id']}/periods",
        json={"period_start": "2026-04-01", "period_end": "2026-06-30"},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "PERIOD_CONFLICT"

    listed = await api_client.get(f"/api/clients/{client['id']}/periods")
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [created.json()["id"]]

    invalid = await api_client.post(
        f"/api/clients/{client['id']}/periods",
        json={"period_start": "2026-06-30", "period_end": "2026-04-01"},
    )
    assert invalid.status_code == 422


async def test_period_for_another_tenants_client_is_a_404(
    api_client: AsyncClient, seeded_user: dict[str, str], seeded_tenants: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)

    response = await api_client.post(
        f"/api/clients/{seeded_tenants['client_b']}/periods",
        json={"period_start": "2026-04-01", "period_end": "2026-06-30"},
    )
    assert response.status_code == 404

    listed = await api_client.get(f"/api/clients/{seeded_tenants['client_b']}/periods")
    assert listed.status_code == 404


async def test_search_matches_name_gstin_and_email_server_side(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)
    created = await api_client.post(
        "/api/clients",
        json=_client_body(
            legal_name="Searchable Shipping Co",
            display_name="ShipCo",
            gstin="29ABCDE9876F1Z2",
            email="ops@shipco.example",
        ),
    )
    assert created.status_code == 201, created.text

    async def search(q: str) -> list[str]:
        response = await api_client.get("/api/clients", params={"q": q})
        assert response.status_code == 200, response.text
        return [item["legal_name"] for item in response.json()["items"]]

    assert "Searchable Shipping Co" in await search("shipco")
    assert "Searchable Shipping Co" in await search("shipping")
    assert "Searchable Shipping Co" in await search("29abcde9876f1z2")
    assert "Searchable Shipping Co" in await search("ops@shipco")
    assert await search("no-such-client-xyz") == []
    # Wildcards in the needle are literal, not patterns.
    assert await search("%") == []
