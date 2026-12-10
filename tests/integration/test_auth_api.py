"""End-to-end auth behaviour over the real API and the real app database role."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from tests.support import app_async_url

from apps.api.main import create_app
from backend.application.security.tokens import digest_refresh_token
from backend.infrastructure.config import get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine

pytestmark = pytest.mark.integration


def cookie_headers(response: object, name: str) -> list[str]:
    headers: list[str] = response.headers.get_list("set-cookie")  # type: ignore[attr-defined]
    return [h for h in headers if h.startswith(f"{name}=")]


def cookie_value(response: object, name: str) -> str:
    header = cookie_headers(response, name)[0]
    return header.split(";", 1)[0].split("=", 1)[1]


@asynccontextmanager
async def _client_with(test_database_url: URL, **overrides: object) -> AsyncIterator[AsyncClient]:
    settings = get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False),
            **overrides,
        }
    )
    configure_engine(settings.database_url)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://api.local"
        ) as client:
            yield client
    finally:
        await dispose_engine()


@pytest.fixture()
async def api(api_client: AsyncClient) -> AsyncClient:
    return api_client


async def _login(api: AsyncClient, seeded_user: dict[str, str]) -> object:
    return await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )


async def test_login_sets_httponly_cookies_and_leaks_no_token(
    api: AsyncClient, seeded_user: dict[str, str]
) -> None:
    response = await _login(api, seeded_user)

    assert response.status_code == 200, response.text
    body = response.text
    assert seeded_user["email"] in body
    assert "access_token" not in body
    assert "refresh_token" not in body

    access = cookie_headers(response, "lo_access")
    refresh = cookie_headers(response, "lo_refresh")
    assert len(access) == 1 and len(refresh) == 1

    access_header = access[0]
    assert "HttpOnly" in access_header
    assert "Path=/" in access_header
    assert "SameSite=lax" in access_header

    refresh_header = refresh[0]
    assert "HttpOnly" in refresh_header
    assert "Path=/api/auth" in refresh_header
    assert "SameSite=strict" in refresh_header

    assert cookie_value(response, "lo_access") not in body
    assert cookie_value(response, "lo_refresh") not in body


async def test_access_token_is_short_lived(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    from backend.application.security.tokens import decode_access_token

    response = await _login(api, seeded_user)
    settings = get_settings()

    claims = decode_access_token(settings, cookie_value(response, "lo_access"))
    assert claims["exp"] - claims["iat"] == settings.access_token_ttl_seconds


async def test_login_rejects_bad_password_and_unknown_email_identically(
    api: AsyncClient, seeded_user: dict[str, str]
) -> None:
    bad_password = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": "wrong-password"},
    )
    unknown = await api.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "whatever"},
    )

    assert bad_password.status_code == 401
    assert unknown.status_code == 401
    assert bad_password.json()["error"]["code"] == "INVALID_CREDENTIALS"
    assert unknown.json()["error"]["code"] == "INVALID_CREDENTIALS"
    assert unknown.json()["error"]["message"] == bad_password.json()["error"]["message"]
    assert "nobody@example.com" not in unknown.text


async def test_me_requires_a_session_and_identifies_the_caller(
    api: AsyncClient, seeded_user: dict[str, str]
) -> None:
    anonymous = await api.get("/api/auth/me")
    assert anonymous.status_code == 401
    assert anonymous.json()["error"]["code"] == "UNAUTHENTICATED"

    await _login(api, seeded_user)
    current = await api.get("/api/auth/me")

    assert current.status_code == 200, current.text
    assert current.json()["email"] == seeded_user["email"]
    assert current.json()["id"] == seeded_user["user"]


async def test_refresh_rotates_the_token_and_stores_only_hashes(
    api: AsyncClient, seeded_user: dict[str, str], test_database_url: URL
) -> None:
    login_response = await _login(api, seeded_user)
    first_refresh = cookie_value(login_response, "lo_refresh")

    refreshed = await api.post("/api/auth/refresh")
    assert refreshed.status_code == 200, refreshed.text
    second_refresh = cookie_value(refreshed, "lo_refresh")

    assert second_refresh != first_refresh

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        stored = [
            row[0] for row in conn.execute(text("SELECT token_hash FROM auth_refresh_tokens"))
        ]
        raw_hits = conn.execute(
            text("SELECT count(*) FROM auth_refresh_tokens WHERE token_hash IN (:a, :b)"),
            {"a": first_refresh, "b": second_refresh},
        ).scalar_one()
    engine.dispose()

    assert digest_refresh_token(first_refresh) in stored
    assert digest_refresh_token(second_refresh) in stored
    assert raw_hits == 0
    assert first_refresh not in stored
    assert second_refresh not in stored


async def test_immediate_reuse_within_grace_does_not_kill_the_session(
    api: AsyncClient, seeded_user: dict[str, str]
) -> None:
    login_response = await _login(api, seeded_user)
    first_refresh = cookie_value(login_response, "lo_refresh")

    rotated = await api.post("/api/auth/refresh")
    second_refresh = cookie_value(rotated, "lo_refresh")

    api.cookies.set("lo_refresh", first_refresh, path="/api/auth", domain="api.local")
    replay = await api.post("/api/auth/refresh")

    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "REFRESH_IN_PROGRESS"

    # The healthy session survives a benign double-submit.
    api.cookies.set("lo_refresh", second_refresh, path="/api/auth", domain="api.local")
    still_ok = await api.post("/api/auth/refresh")
    assert still_ok.status_code == 200, still_ok.text


async def test_reuse_outside_grace_revokes_the_whole_session(
    test_database_url: URL, seeded_user: dict[str, str]
) -> None:
    async with _client_with(test_database_url, refresh_token_grace_seconds=0) as api:
        login_response = await _login(api, seeded_user)
        first_refresh = cookie_value(login_response, "lo_refresh")

        rotated = await api.post("/api/auth/refresh")
        second_refresh = cookie_value(rotated, "lo_refresh")

        await asyncio.sleep(1.1)  # past a zero-second grace window
        api.cookies.set("lo_refresh", first_refresh, path="/api/auth", domain="api.local")
        replay = await api.post("/api/auth/refresh")

        assert replay.status_code == 401
        assert replay.json()["error"]["code"] == "REFRESH_TOKEN_REUSED"

        api.cookies.set("lo_refresh", second_refresh, path="/api/auth", domain="api.local")
        after = await api.post("/api/auth/refresh")
        assert after.status_code == 401
        assert after.json()["error"]["code"] == "SESSION_REVOKED"


async def test_logout_revokes_the_session_and_clears_cookies(
    api: AsyncClient, seeded_user: dict[str, str]
) -> None:
    await _login(api, seeded_user)
    refresh_token = cookie_value(await api.post("/api/auth/refresh"), "lo_refresh")

    logout = await api.post("/api/auth/logout")
    assert logout.status_code == 204
    cleared = cookie_headers(logout, "lo_refresh")[0]
    assert "Max-Age=0" in cleared or "expires" in cleared.lower()

    api.cookies.set("lo_refresh", refresh_token, path="/api/auth", domain="api.local")
    after = await api.post("/api/auth/refresh")
    assert after.status_code == 401


async def test_cross_site_origin_is_rejected_for_state_changes(
    api: AsyncClient, seeded_user: dict[str, str]
) -> None:
    blocked = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
        headers={"Origin": "http://evil.example"},
    )

    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"


async def test_allowed_origin_is_accepted(api: AsyncClient, seeded_user: dict[str, str]) -> None:
    allowed = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
        headers={"Origin": "http://localhost:3000"},
    )

    assert allowed.status_code == 200, allowed.text
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert allowed.headers["access-control-allow-credentials"] == "true"


async def test_refresh_preserves_the_selected_tenant(
    api: AsyncClient, seeded_user: dict[str, str]
) -> None:
    from backend.application.security.tokens import decode_access_token

    await _login(api, seeded_user)
    selected = await api.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    assert selected.status_code == 200, selected.text

    refreshed = await api.post("/api/auth/refresh")
    assert refreshed.status_code == 200, refreshed.text

    claims = decode_access_token(get_settings(), cookie_value(refreshed, "lo_access"))
    assert claims["tid"] == seeded_user["tenant"]
