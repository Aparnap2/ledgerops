"""Metric snapshots API (T-5.2): creation, reads, tenancy, permissions.

The owner creates a snapshot from the worked ROI example (empty
tenant dashboard is fine) and the stored roi/baseline JSONB, the list
and detail reads, and the audit event are all reconciled against the
hand-computed figures. A bookkeeper (REVIEW_DOCUMENTS without
MANAGE_FIRM) can read but not create; another tenant's snapshot id is
a 404; an inverted period is a 422.
"""

import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import Any, cast

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from backend.application.security.passwords import hash_password

pytestmark = pytest.mark.integration

EXPECTED_ROI: dict[str, Any] = {
    "minutes_saved_per_doc": "18",
    "capacity_hours_released_per_month": "300.0000",
    "capacity_value_cents": 1_800_000,
    "cash_savings_cents": -35_000,
    "monthly_benefit_cents": 1_760_000,
    "roi_percent": "3520.00",
    "payback_months": "0.11",
}

EXPECTED_BASELINE: dict[str, Any] = {
    "baseline_minutes_per_doc": "30",
    "pilot_minutes_per_doc": "12",
    "monthly_volume": 1000,
    "labor_cents_per_hour": 6000,
    "recurring_software_cost_cents": 50000,
    "implementation_cost_cents": 200000,
    "avoided_rework_cents": 10000,
    "overtime_avoided_cents": 5000,
}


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
    """Seeded owner plus a BOOKKEEPER member of the same firm."""
    bookkeeper_id = str(uuid.uuid4())
    email = f"bookkeeper-{uuid.uuid4().hex[:8]}@example.com"
    password = "bookkeeper password correct"
    _owner_execute(
        test_database_url,
        "INSERT INTO users (id, email, full_name, password_hash) VALUES (:id, :email, :name, :hash)",
        {
            "id": bookkeeper_id,
            "email": email,
            "name": "Bookkeeper",
            "hash": hash_password(password),
        },
    )
    _owner_execute(
        test_database_url,
        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, 'BOOKKEEPER')",
        {"t": seeded_user["tenant"], "u": bookkeeper_id},
    )
    info: dict[str, Any] = {
        **seeded_user,
        "bookkeeper": {"id": bookkeeper_id, "email": email, "password": password},
    }
    yield info
    tenant = seeded_user["tenant"]
    _owner_execute(
        test_database_url, "DELETE FROM metric_snapshots WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(
        test_database_url, "DELETE FROM audit_events WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(
        test_database_url, "DELETE FROM memberships WHERE user_id = :u", {"u": bookkeeper_id}
    )
    _owner_execute(test_database_url, "DELETE FROM users WHERE id = :u", {"u": bookkeeper_id})


def _payload() -> dict[str, Any]:
    return {
        "period_start": "2026-01-01",
        "period_end": "2026-01-31",
        **EXPECTED_BASELINE,
    }


async def _login(api: AsyncClient, email: str, password: str, tenant_id: str) -> None:
    login = await api.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": tenant_id})
    assert selected.status_code == 200, selected.text


async def _as_owner(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(api, firm["email"], firm["password"], firm["tenant"])


async def _create_snapshot(api: AsyncClient) -> dict[str, Any]:
    response = await api.post("/api/metrics/snapshots", json=_payload())
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def _seed_other_tenant_snapshot(test_database_url: URL) -> tuple[str, str]:
    """A snapshot row under a throwaway tenant; returns (tenant_id, snapshot_id)."""
    tenant_id = str(uuid.uuid4())
    snapshot_id = str(uuid.uuid4())
    _owner_execute(
        test_database_url,
        "INSERT INTO tenants (id, name, slug) VALUES (:id, 'Other Firm', :slug)",
        {"id": tenant_id, "slug": f"other-{tenant_id[:8]}"},
    )
    _owner_execute(
        test_database_url,
        "INSERT INTO metric_snapshots "
        "(id, tenant_id, period_start, period_end, metrics, roi, baseline) "
        "VALUES (:id, :t, '2026-01-01', '2026-01-31', '{}'::jsonb, '{}'::jsonb, '{}'::jsonb)",
        {"id": snapshot_id, "t": tenant_id},
    )
    return tenant_id, snapshot_id


def _delete_other_tenant(test_database_url: URL, tenant_id: str) -> None:
    _owner_execute(
        test_database_url, "DELETE FROM metric_snapshots WHERE tenant_id = :t", {"t": tenant_id}
    )
    _owner_execute(test_database_url, "DELETE FROM tenants WHERE id = :t", {"t": tenant_id})


async def test_create_snapshot_as_owner_reconciles_roi_and_reads(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)

    body = await _create_snapshot(api_client)

    assert body["period_start"] == "2026-01-01"
    assert body["period_end"] == "2026-01-31"
    assert body["period"] == {"period_start": "2026-01-01", "period_end": "2026-01-31"}
    assert body["roi"] == EXPECTED_ROI
    assert body["baseline"] == EXPECTED_BASELINE
    assert body["metrics"]["documents"]["total"] == 0
    assert body["metrics"]["processing"]["runs_succeeded"] == 0
    assert datetime.fromisoformat(body["created_at"]).tzinfo is not None

    rows = _owner_rows(
        test_database_url,
        "SELECT metrics, roi, baseline, created_by FROM metric_snapshots WHERE id = :id",
        {"id": body["id"]},
    )
    assert len(rows) == 1
    assert rows[0]["roi"] == EXPECTED_ROI
    assert rows[0]["baseline"] == EXPECTED_BASELINE
    assert rows[0]["metrics"] == body["metrics"]
    assert str(rows[0]["created_by"]) == firm["user"]

    audit_rows = _owner_rows(
        test_database_url,
        "SELECT action FROM audit_events WHERE tenant_id = :t AND resource_id = :r",
        {"t": firm["tenant"], "r": body["id"]},
    )
    assert [row["action"] for row in audit_rows] == ["metric_snapshot.created"]

    listing = await api_client.get("/api/metrics/snapshots")
    assert listing.status_code == 200, listing.text
    listed = cast(dict[str, Any], listing.json())
    assert [item["id"] for item in listed["items"]] == [body["id"]]
    assert listed["items"][0]["roi"] == EXPECTED_ROI
    assert listed["next_cursor"] is None

    detail = await api_client.get(f"/api/metrics/snapshots/{body['id']}")
    assert detail.status_code == 200, detail.text
    detail_body = cast(dict[str, Any], detail.json())
    assert detail_body["roi"] == EXPECTED_ROI
    assert detail_body["baseline"] == EXPECTED_BASELINE
    assert detail_body["period"] == body["period"]


async def test_bookkeeper_cannot_create_but_can_read(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    created = await _create_snapshot(api_client)

    bookkeeper = firm["bookkeeper"]
    await _login(api_client, bookkeeper["email"], bookkeeper["password"], firm["tenant"])

    post = await api_client.post("/api/metrics/snapshots", json=_payload())
    assert post.status_code == 403, post.text
    assert post.json()["error"]["code"] == "FORBIDDEN"

    listing = await api_client.get("/api/metrics/snapshots")
    assert listing.status_code == 200, listing.text
    listed = cast(dict[str, Any], listing.json())
    assert [item["id"] for item in listed["items"]] == [created["id"]]

    detail = await api_client.get(f"/api/metrics/snapshots/{created['id']}")
    assert detail.status_code == 200, detail.text
    assert cast(dict[str, Any], detail.json())["roi"] == EXPECTED_ROI


async def test_cross_tenant_snapshot_is_404(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    created = await _create_snapshot(api_client)
    other_tenant, other_snapshot = _seed_other_tenant_snapshot(test_database_url)
    try:
        response = await api_client.get(f"/api/metrics/snapshots/{other_snapshot}")
        assert response.status_code == 404, response.text
        assert response.json()["error"]["code"] == "NOT_FOUND"

        listing = await api_client.get("/api/metrics/snapshots")
        assert listing.status_code == 200, listing.text
        listed = cast(dict[str, Any], listing.json())
        ids = [item["id"] for item in listed["items"]]
        assert created["id"] in ids
        assert other_snapshot not in ids
    finally:
        _delete_other_tenant(test_database_url, other_tenant)


async def test_inverted_period_is_422(api_client: AsyncClient, firm: dict[str, Any]) -> None:
    await _as_owner(api_client, firm)

    payload = _payload()
    payload["period_start"] = "2026-02-01"
    payload["period_end"] = "2026-01-01"
    response = await api_client.post("/api/metrics/snapshots", json=payload)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_snapshots_unauthenticated_is_401(api_client: AsyncClient) -> None:
    response = await api_client.get("/api/metrics/snapshots")
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
