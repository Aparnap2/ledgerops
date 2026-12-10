"""Team membership: invites, role changes and owner-safety invariants."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from backend.application.policies import TenantRole
from backend.application.services import members as member_service
from backend.infrastructure.database.session import session_factory, set_tenant_context
from backend.infrastructure.errors import AppError

pytestmark = pytest.mark.integration


def _owner_engine(database_url: URL):
    return create_engine(database_url)


def _set_membership(database_url: URL, *, tenant_id: str, user_id: str, **fields: object) -> None:
    assignments = ", ".join(f"{key} = :{key}" for key in fields)
    engine = _owner_engine(database_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                f"UPDATE memberships SET {assignments} "  # noqa: S608 - whitelisted keys
                "WHERE tenant_id = :tenant_id AND user_id = :user_id"
            ),
            {"tenant_id": tenant_id, "user_id": user_id, **fields},
        )
    engine.dispose()


def _insert_user(database_url: URL, email: str, full_name: str = "Existing") -> str:
    engine = _owner_engine(database_url)
    with engine.begin() as conn:
        user_id = conn.execute(
            text("INSERT INTO users (email, full_name) VALUES (:email, :name) RETURNING id"),
            {"email": email, "name": full_name},
        ).scalar_one()
    engine.dispose()
    return str(user_id)


def _delete_user(database_url: URL, user_id: str) -> None:
    engine = _owner_engine(database_url)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM memberships WHERE user_id = :id"), {"id": user_id})
        conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    engine.dispose()


async def _enter_firm(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    login = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    assert selected.status_code == 200, selected.text


def _invite_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "email": f"bookkeeper-{uuid.uuid4().hex[:8]}@example.com",
        "full_name": "New Bookkeeper",
        "role": "BOOKKEEPER",
    }
    body.update(overrides)
    return body


async def test_invite_creates_passwordless_user_and_invited_membership(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_client, seeded_user)
    body = _invite_body()

    response = await api_client.post("/api/members/invite", json=body)
    assert response.status_code == 201, response.text
    invited = response.json()
    assert invited["status"] == "INVITED"
    assert invited["role"] == "BOOKKEEPER"

    engine = _owner_engine(test_database_url)
    with engine.connect() as conn:
        user = conn.execute(
            text("SELECT email, password_hash FROM users WHERE id = :id"),
            {"id": invited["user_id"]},
        ).one()
    engine.dispose()
    assert user.email == body["email"]
    assert user.password_hash is None  # cannot sign in until a password is set


async def test_duplicate_invite_is_a_conflict(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)
    body = _invite_body()

    assert (await api_client.post("/api/members/invite", json=body)).status_code == 201
    duplicate = await api_client.post("/api/members/invite", json=body)

    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "MEMBERSHIP_EXISTS"


async def test_invite_reuses_an_existing_global_user(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_client, seeded_user)
    email = f"existing-{uuid.uuid4().hex[:8]}@example.com"
    existing_user = _insert_user(test_database_url, email)

    invited = await api_client.post(
        "/api/members/invite",
        json={"email": email.upper(), "full_name": "Existing Person", "role": "AUDITOR"},
    )

    assert invited.status_code == 201, invited.text
    assert invited.json()["user_id"] == existing_user

    engine = _owner_engine(test_database_url)
    with engine.connect() as conn:
        count = conn.execute(
            text("SELECT count(*) FROM users WHERE email = :email"), {"email": email}
        ).scalar_one()
    engine.dispose()
    assert count == 1
    _delete_user(test_database_url, existing_user)


async def test_list_members_includes_owner_and_invitee(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)
    invited = (await api_client.post("/api/members/invite", json=_invite_body())).json()

    listing = await api_client.get("/api/members")
    assert listing.status_code == 200, listing.text
    members = listing.json()
    by_user = {member["user_id"]: member for member in members}

    assert by_user[seeded_user["user"]]["role"] == "OWNER"
    assert by_user[seeded_user["user"]]["status"] == "ACTIVE"
    assert by_user[invited["user_id"]]["status"] == "INVITED"


async def test_role_and_manager_flag_can_be_updated(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)
    invited = (await api_client.post("/api/members/invite", json=_invite_body())).json()

    updated = await api_client.patch(
        f"/api/members/{invited['user_id']}",
        json={
            "role": "OPERATIONS_MANAGER",
            "status": "ACTIVE",
            "manager_can_approve": True,
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["role"] == "OPERATIONS_MANAGER"
    assert body["status"] == "ACTIVE"
    assert body["manager_can_approve"] is True


async def test_last_owner_cannot_be_demoted(
    api_client: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _enter_firm(api_client, seeded_user)

    response = await api_client.patch(
        f"/api/members/{seeded_user['user']}", json={"role": "BOOKKEEPER"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LAST_OWNER"

    revoke = await api_client.delete(f"/api/members/{seeded_user['user']}")
    assert revoke.status_code == 409
    assert revoke.json()["error"]["code"] == "LAST_OWNER"


async def test_only_an_owner_may_grant_owner(
    app_settings: object, seeded_user: dict[str, str]
) -> None:
    tenant_id = uuid.UUID(seeded_user["tenant"])
    user_id = uuid.UUID(seeded_user["user"])

    async with session_factory()() as session, session.begin():
        await set_tenant_context(session, tenant_id)
        with pytest.raises(AppError) as error:
            await member_service.update_membership(
                session,
                tenant_id=tenant_id,
                actor_id=user_id,
                actor_role=TenantRole.ADMIN,
                target_user_id=user_id,
                changes={"role": TenantRole.OWNER},
            )
    assert error.value.code == "FORBIDDEN"
    assert error.value.status_code == 403


async def test_revoke_member(api_client: AsyncClient, seeded_user: dict[str, str]) -> None:
    await _enter_firm(api_client, seeded_user)
    invited = (await api_client.post("/api/members/invite", json=_invite_body())).json()

    revoked = await api_client.delete(f"/api/members/{invited['user_id']}")
    assert revoked.status_code == 204

    listing = await api_client.get("/api/members")
    by_user = {member["user_id"]: member for member in listing.json()}
    assert by_user[invited["user_id"]]["status"] == "REVOKED"


async def test_bookkeeper_cannot_manage_members(
    api_client: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    await _enter_firm(api_client, seeded_user)
    _set_membership(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="BOOKKEEPER",
    )

    assert (await api_client.get("/api/members")).status_code == 403
    invite = await api_client.post("/api/members/invite", json=_invite_body())
    assert invite.status_code == 403
