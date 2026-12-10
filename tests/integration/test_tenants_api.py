"""Tenant switching: membership and role are re-resolved from the database."""

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

pytestmark = pytest.mark.integration


def _update_membership(
    database_url: URL, *, tenant_id: str, user_id: str, **fields: object
) -> None:
    allowed = {"role", "status", "manager_can_approve"}
    unknown = set(fields) - allowed
    if unknown:
        raise AssertionError(f"unsupported fields: {unknown}")

    assignments = ", ".join(f"{key} = :{key}" for key in fields)
    engine = create_engine(database_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                f"UPDATE memberships SET {assignments} "  # noqa: S608 - keys are whitelisted
                "WHERE tenant_id = :tenant_id AND user_id = :user_id"
            ),
            {"tenant_id": tenant_id, "user_id": user_id, **fields},
        )
    engine.dispose()


async def _login(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    response = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert response.status_code == 200, response.text


async def test_list_tenants_returns_only_the_callers_memberships(
    api_client: AsyncClient, seeded_user: dict[str, str], seeded_tenants: dict[str, str]
) -> None:
    await _login(api_client, seeded_user)

    response = await api_client.get("/api/auth/tenants")

    assert response.status_code == 200, response.text
    tenants = response.json()
    ids = {tenant["id"] for tenant in tenants}
    assert ids == {seeded_user["tenant"]}
    assert seeded_tenants["tenant_a"] not in ids
    assert tenants[0]["role"] == "OWNER"


async def test_selecting_own_tenant_reissues_access_with_that_tenant(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _login(api_client, seeded_user)

    selected = await api_client.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})

    assert selected.status_code == 200, selected.text
    body = selected.json()
    assert body["tenant"]["id"] == seeded_user["tenant"]
    assert body["role"] == "OWNER"
    assert "manage_firm" in body["permissions"]

    context = await api_client.get("/api/auth/tenant")
    assert context.status_code == 200, context.text
    assert context.json()["tenant"]["id"] == seeded_user["tenant"]


async def test_selecting_a_tenant_without_membership_is_forbidden(
    api_client: AsyncClient, seeded_user: dict[str, str], seeded_tenants: dict[str, str]
) -> None:
    await _login(api_client, seeded_user)

    response = await api_client.post(
        "/api/auth/tenant", json={"tenant_id": seeded_tenants["tenant_a"]}
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "TENANT_FORBIDDEN"
    # Existence of another firm is not disclosed.
    assert seeded_tenants["tenant_a"] not in response.text


async def test_tenant_scoped_route_requires_a_selected_tenant(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _login(api_client, seeded_user)

    response = await api_client.get("/api/auth/tenant")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TENANT_REQUIRED"


async def test_revoked_membership_fails_closed_even_with_a_valid_token(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _login(api_client, seeded_user)
    selected = await api_client.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    assert selected.status_code == 200

    _update_membership(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        status="REVOKED",
    )

    # The access token is still cryptographically valid and still names the
    # tenant; authorization must still refuse it.
    blocked = await api_client.get("/api/auth/tenant")
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "MEMBERSHIP_INACTIVE"

    # The firm also disappears from the selectable list.
    listed = await api_client.get("/api/auth/tenants")
    assert listed.status_code == 200
    assert listed.json() == []


async def test_suspended_membership_cannot_be_selected(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _login(api_client, seeded_user)
    _update_membership(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        status="SUSPENDED",
    )

    response = await api_client.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "TENANT_FORBIDDEN"


async def test_permissions_reflect_the_stored_role_not_the_token(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _login(api_client, seeded_user)
    assert (
        await api_client.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    ).status_code == 200

    _update_membership(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="BOOKKEEPER",
    )

    context = await api_client.get("/api/auth/tenant")
    assert context.status_code == 200, context.text
    body = context.json()

    assert body["role"] == "BOOKKEEPER"
    assert "approve_documents" not in body["permissions"]
    assert "export_documents" not in body["permissions"]
    assert set(body["permissions"]) == {
        "upload_documents",
        "review_documents",
        "resolve_exceptions",
    }


async def test_manager_approval_flag_is_read_per_request(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _login(api_client, seeded_user)
    await api_client.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})

    _update_membership(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="OPERATIONS_MANAGER",
        manager_can_approve=False,
    )
    without = await api_client.get("/api/auth/tenant")
    assert "approve_documents" not in without.json()["permissions"]

    _update_membership(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        manager_can_approve=True,
    )
    with_flag = await api_client.get("/api/auth/tenant")
    assert "approve_documents" in with_flag.json()["permissions"]
