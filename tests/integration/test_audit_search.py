"""Audit Search API (T-5.3): permission, filters, keyset pagination.

Audit rows are inserted directly through the owner engine with explicit
``created_at`` values so ordering and window filters are deterministic. The
firm has the seeded OWNER plus BOOKKEEPER and AUDITOR members with known
passwords, mirroring ``test_exceptions_api.py``.
"""

import base64
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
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


def _add_member(database_url: URL, *, tenant_id: str, role: str, label: str) -> dict[str, str]:
    user_id = str(uuid.uuid4())
    email = f"{label}-{uuid.uuid4().hex[:8]}@example.com"
    password = f"{label} password correct"
    _owner_execute(
        database_url,
        "INSERT INTO users (id, email, full_name, password_hash) "
        "VALUES (:id, :email, :name, :hash)",
        {
            "id": user_id,
            "email": email,
            "name": label.title(),
            "hash": hash_password(password),
        },
    )
    _owner_execute(
        database_url,
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, :role)",
        {"t": tenant_id, "u": user_id, "role": role},
    )
    return {"id": user_id, "email": email, "password": password}


@pytest.fixture()
def firm(seeded_user: dict[str, str], test_database_url: URL) -> Iterator[dict[str, Any]]:
    """The seeded owner plus BOOKKEEPER and AUDITOR members with passwords."""
    bookkeeper = _add_member(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        role="BOOKKEEPER",
        label="bookkeeper",
    )
    auditor = _add_member(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        role="AUDITOR",
        label="auditor",
    )
    info: dict[str, Any] = {
        **seeded_user,
        "bookkeeper_id": bookkeeper["id"],
        "bookkeeper_email": bookkeeper["email"],
        "bookkeeper_password": bookkeeper["password"],
        "auditor_id": auditor["id"],
        "auditor_email": auditor["email"],
        "auditor_password": auditor["password"],
    }
    yield info
    tenant = seeded_user["tenant"]
    _owner_execute(
        test_database_url, "DELETE FROM audit_events WHERE tenant_id = :t", {"t": tenant}
    )
    for member_id in (bookkeeper["id"], auditor["id"]):
        _owner_execute(
            test_database_url,
            "DELETE FROM memberships WHERE user_id = :u",
            {"u": member_id},
        )
        _owner_execute(test_database_url, "DELETE FROM users WHERE id = :u", {"u": member_id})


def _at(hour: int) -> datetime:
    return datetime(2026, 1, 1, hour, 0, tzinfo=UTC)


def _iso(hour: int) -> str:
    return _at(hour).isoformat().replace("+00:00", "Z")


def _insert_audit(
    database_url: URL,
    *,
    tenant_id: str,
    actor_type: str,
    actor_id: str | None,
    action: str,
    resource_type: str,
    resource_id: str,
    created_at: datetime,
    before_data: dict[str, Any] | None = None,
    after_data: dict[str, Any] | None = None,
    request_id: str | None = None,
    correlation_id: str | None = None,
) -> str:
    event_id = str(uuid.uuid4())
    engine = create_engine(database_url)
    try:
        with engine.begin() as conn:
            returned = conn.execute(
                text(
                    "INSERT INTO audit_events "
                    "(id, tenant_id, actor_type, actor_id, action, resource_type, "
                    " resource_id, before_data, after_data, request_id, correlation_id, "
                    " created_at) "
                    "VALUES (:id, :tenant_id, :actor_type, :actor_id, :action, "
                    " :resource_type, :resource_id, CAST(:before_data AS jsonb), "
                    " CAST(:after_data AS jsonb), :request_id, :correlation_id, "
                    " :created_at) "
                    "RETURNING id"
                ),
                {
                    "id": event_id,
                    "tenant_id": tenant_id,
                    "actor_type": actor_type,
                    "actor_id": actor_id,
                    "action": action,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "before_data": json.dumps(before_data) if before_data is not None else None,
                    "after_data": json.dumps(after_data) if after_data is not None else None,
                    "request_id": request_id,
                    "correlation_id": correlation_id,
                    "created_at": created_at,
                },
            ).scalar_one()
    finally:
        engine.dispose()
    return str(returned)


def _seed_events(
    database_url: URL,
    firm: dict[str, Any],
    *,
    other_tenant_id: str | None = None,
    other_actor_id: str | None = None,
) -> dict[str, str]:
    """Five events for the firm tenant (10:00-14:00), plus one foreign event."""
    tenant = str(firm["tenant"])
    ids: dict[str, str] = {
        "client_resource": str(firm["client"]),
        "doc1_resource": str(uuid.uuid4()),
        "doc2_resource": str(uuid.uuid4()),
        "export_resource": str(uuid.uuid4()),
    }
    ids["e1"] = _insert_audit(
        database_url,
        tenant_id=tenant,
        actor_type="USER",
        actor_id=str(firm["user"]),
        action="client.created",
        resource_type="client",
        resource_id=ids["client_resource"],
        created_at=_at(10),
        after_data={"legal_name": "Acme"},
        request_id="req-audit-search-1",
        correlation_id="corr-audit-search-1",
    )
    ids["e2"] = _insert_audit(
        database_url,
        tenant_id=tenant,
        actor_type="USER",
        actor_id=str(firm["user"]),
        action="client.updated",
        resource_type="client",
        resource_id=ids["client_resource"],
        created_at=_at(11),
        before_data={"legal_name": "Old Acme"},
        after_data={"legal_name": "Acme"},
    )
    ids["e3"] = _insert_audit(
        database_url,
        tenant_id=tenant,
        actor_type="USER",
        actor_id=str(firm["bookkeeper_id"]),
        action="document.uploaded",
        resource_type="document",
        resource_id=ids["doc1_resource"],
        created_at=_at(12),
    )
    ids["e4"] = _insert_audit(
        database_url,
        tenant_id=tenant,
        actor_type="SYSTEM",
        actor_id=None,
        action="document.uploaded",
        resource_type="document",
        resource_id=ids["doc2_resource"],
        created_at=_at(13),
    )
    ids["e5"] = _insert_audit(
        database_url,
        tenant_id=tenant,
        actor_type="SERVICE",
        actor_id=None,
        action="export.downloaded",
        resource_type="export",
        resource_id=ids["export_resource"],
        created_at=_at(14),
    )
    if other_tenant_id is not None:
        ids["other"] = _insert_audit(
            database_url,
            tenant_id=other_tenant_id,
            actor_type="USER",
            actor_id=other_actor_id,
            action="client.created",
            resource_type="client",
            resource_id=str(uuid.uuid4()),
            created_at=_at(15),
        )
    return ids


async def _login(api: AsyncClient, email: str, password: str, tenant_id: str) -> None:
    login = await api.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": tenant_id})
    assert selected.status_code == 200, selected.text


async def _as_owner(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(api, str(firm["email"]), str(firm["password"]), str(firm["tenant"]))


async def _as_bookkeeper(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(
        api, str(firm["bookkeeper_email"]), str(firm["bookkeeper_password"]), str(firm["tenant"])
    )


async def _as_auditor(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(
        api, str(firm["auditor_email"]), str(firm["auditor_password"]), str(firm["tenant"])
    )


async def _list(api: AsyncClient, **params: Any) -> dict[str, Any]:
    response = await api.get("/api/audit/events", params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _ids(body: dict[str, Any]) -> list[str]:
    return [str(item["id"]) for item in body["items"]]


async def test_owner_lists_only_own_tenant_events_newest_first(
    api_client: AsyncClient,
    firm: dict[str, Any],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
) -> None:
    seeded = _seed_events(
        test_database_url,
        firm,
        other_tenant_id=seeded_tenants["tenant_b"],
        other_actor_id=seeded_tenants["user_b"],
    )
    await _as_owner(api_client, firm)

    body = await _list(api_client)
    assert _ids(body) == [seeded["e5"], seeded["e4"], seeded["e3"], seeded["e2"], seeded["e1"]]
    assert seeded["other"] not in _ids(body)
    assert all(item["tenant_id"] == firm["tenant"] for item in body["items"])
    assert body["next_cursor"] is None

    first = next(item for item in body["items"] if item["id"] == seeded["e1"])
    assert set(first) == {
        "id",
        "tenant_id",
        "actor_type",
        "actor_id",
        "action",
        "resource_type",
        "resource_id",
        "before_data",
        "after_data",
        "request_id",
        "correlation_id",
        "created_at",
    }
    assert first["actor_type"] == "USER"
    assert first["actor_id"] == firm["user"]
    assert first["action"] == "client.created"
    assert first["resource_type"] == "client"
    assert first["resource_id"] == seeded["client_resource"]
    assert first["before_data"] is None
    assert first["after_data"] == {"legal_name": "Acme"}
    assert first["request_id"] == "req-audit-search-1"
    assert first["correlation_id"] == "corr-audit-search-1"
    assert str(first["created_at"]).startswith("2026-01-01T10:00:00")


async def test_bookkeeper_is_forbidden(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    _seed_events(test_database_url, firm)
    await _as_bookkeeper(api_client, firm)

    response = await api_client.get("/api/audit/events")
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_auditor_can_list_events(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_events(test_database_url, firm)
    await _as_auditor(api_client, firm)

    body = await _list(api_client)
    assert _ids(body) == [seeded["e5"], seeded["e4"], seeded["e3"], seeded["e2"], seeded["e1"]]


async def test_filters_narrow_results(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_events(test_database_url, firm)
    await _as_owner(api_client, firm)

    assert _ids(await _list(api_client, action="document.uploaded")) == [
        seeded["e4"],
        seeded["e3"],
    ]
    assert _ids(await _list(api_client, resource_type="client")) == [seeded["e2"], seeded["e1"]]
    assert _ids(await _list(api_client, actor_type="SYSTEM")) == [seeded["e4"]]
    assert _ids(await _list(api_client, actor_type="SERVICE")) == [seeded["e5"]]
    assert _ids(await _list(api_client, actor_id=firm["user"])) == [seeded["e2"], seeded["e1"]]
    assert _ids(await _list(api_client, resource_id=seeded["client_resource"])) == [
        seeded["e2"],
        seeded["e1"],
    ]
    assert _ids(await _list(api_client, resource_id=seeded["doc1_resource"])) == [seeded["e3"]]
    assert _ids(await _list(api_client, action="document.uploaded", actor_type="USER")) == [
        seeded["e3"]
    ]

    # ``from`` is inclusive; ``to`` is exclusive.
    assert _ids(await _list(api_client, **{"from": _iso(12)})) == [
        seeded["e5"],
        seeded["e4"],
        seeded["e3"],
    ]
    assert _ids(await _list(api_client, to=_iso(12))) == [seeded["e2"], seeded["e1"]]
    assert _ids(await _list(api_client, **{"from": _iso(11), "to": _iso(13)})) == [
        seeded["e3"],
        seeded["e2"],
    ]


async def test_pagination_limit_2_walks_all_rows_without_duplicates(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_events(test_database_url, firm)
    await _as_owner(api_client, firm)

    collected: list[str] = []
    page_sizes: list[int] = []
    cursor: str | None = None
    first_cursor: str | None = None
    for _ in range(10):
        params: dict[str, Any] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        body = await _list(api_client, **params)
        page_sizes.append(len(body["items"]))
        collected.extend(_ids(body))
        cursor = body["next_cursor"]
        if first_cursor is None:
            first_cursor = cursor
        if cursor is None:
            break
    else:
        raise AssertionError("pagination did not terminate with a null cursor")

    assert page_sizes == [2, 2, 1]
    assert collected == [seeded["e5"], seeded["e4"], seeded["e3"], seeded["e2"], seeded["e1"]]
    assert len(set(collected)) == len(collected)
    assert cursor is None

    # The cursor is base64url(JSON {created_at, id}) of the page's last row.
    assert first_cursor is not None
    padding = "=" * (-len(first_cursor) % 4)
    payload = json.loads(base64.urlsafe_b64decode(first_cursor + padding).decode("utf-8"))
    assert payload["id"] == seeded["e4"]
    assert str(payload["created_at"]).startswith("2026-01-01T13:00:00")


async def test_bad_cursor_and_bad_params_are_422(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    _seed_events(test_database_url, firm)
    await _as_owner(api_client, firm)

    empty_object = base64.urlsafe_b64encode(b"{}").decode("ascii").rstrip("=")
    wrong_types = (
        base64.urlsafe_b64encode(b'{"created_at": "not-a-datetime", "id": 123}')
        .decode("ascii")
        .rstrip("=")
    )
    for bad_cursor in ("not-a-cursor!!!", empty_object, wrong_types):
        response = await api_client.get("/api/audit/events", params={"cursor": bad_cursor})
        assert response.status_code == 422, (bad_cursor, response.text)
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    for bad_params in ({"limit": 0}, {"limit": 201}, {"actor_id": "not-a-uuid"}):
        response = await api_client.get("/api/audit/events", params=bad_params)
        assert response.status_code == 422, (bad_params, response.text)
