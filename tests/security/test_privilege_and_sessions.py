"""§12.4 cases 4-6: privilege escalation, unauthorized approval, bad sessions."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from httpx import AsyncClient
from sqlalchemy.engine import URL
from tests.security.conftest import (
    enter_seeded,
    evidenced_extraction,
    latest_extraction_id,
    owner_execute,
    owner_value,
    pipeline_document,
    set_membership_role,
    upload_pdf,
)

from backend.application.security.tokens import create_access_token, decode_access_token
from backend.infrastructure.config import Settings

pytestmark = pytest.mark.security

PIPELINE_PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nstream\nprivilege-body\nendstream\n"


def _cookie_value(response: Any, name: str) -> str:
    headers: list[str] = response.headers.get_list("set-cookie")
    header = next(h for h in headers if h.startswith(f"{name}="))
    return header.split(";", 1)[0].split("=", 1)[1]


def _set_access_cookie(api: AsyncClient, token: str) -> None:
    api.cookies.set("lo_access", token, domain="api.local", path="/")


async def test_case04_bookkeeper_cannot_grant_themselves_admin(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    """§12.4 case 4: a bookkeeper cannot grant themselves administrator privileges."""
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    set_membership_role(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="BOOKKEEPER",
    )
    await enter_seeded(api, seeded_user)

    self_promote = await api.patch(f"/api/members/{seeded_user['user']}", json={"role": "OWNER"})
    assert self_promote.status_code == 403, self_promote.text
    assert self_promote.json()["error"]["code"] == "FORBIDDEN"

    promote_admin = await api.patch(f"/api/members/{seeded_user['user']}", json={"role": "ADMIN"})
    assert promote_admin.status_code == 403, promote_admin.text

    invite = await api.post(
        "/api/members/invite",
        json={
            "email": "sneaky-admin@example.com",
            "full_name": "Sneaky",
            "role": "ADMIN",
        },
    )
    assert invite.status_code == 403, invite.text
    assert (await api.get("/api/members")).status_code == 403

    role = owner_value(
        test_database_url,
        "SELECT role FROM memberships WHERE tenant_id = :t AND user_id = :u",
        {"t": seeded_user["tenant"], "u": seeded_user["user"]},
    )
    assert role == "BOOKKEEPER"
    invited = owner_value(
        test_database_url,
        "SELECT count(*) FROM users WHERE email = 'sneaky-admin@example.com'",
        {},
    )
    assert invited == 0


async def test_case04_admin_cannot_grant_owner_role(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    """§12.4 case 4 (extended): a non-OWNER admin cannot mint an OWNER."""
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    set_membership_role(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="ADMIN",
    )
    await enter_seeded(api, seeded_user)

    response = await api.patch(f"/api/members/{seeded_user['user']}", json={"role": "OWNER"})
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"
    role = owner_value(
        test_database_url,
        "SELECT role FROM memberships WHERE tenant_id = :t AND user_id = :u",
        {"t": seeded_user["tenant"], "u": seeded_user["user"]},
    )
    assert role == "ADMIN"


async def test_case05_bookkeeper_cannot_approve(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    test_database_url: URL,
    tmp_path: Path,
    eager_celery: None,
) -> None:
    """§12.4 case 5: a user cannot approve without authorization (BOOKKEEPER -> 403)."""
    api, _settings, _root = security_api
    document_id = await pipeline_document(
        api,
        seeded_user,
        test_database_url,
        tmp_path,
        pdf_bytes=PIPELINE_PDF,
        extraction=evidenced_extraction(),
    )
    extraction_id = latest_extraction_id(test_database_url, seeded_user["tenant"], document_id)

    set_membership_role(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="BOOKKEEPER",
    )
    await enter_seeded(api, seeded_user)

    response = await api.post(
        f"/api/documents/{document_id}/approvals",
        json={"decision": "APPROVE", "expected_extraction_id": extraction_id},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"
    assert (
        owner_value(
            test_database_url,
            "SELECT status FROM documents WHERE id = :id",
            {"id": document_id},
        )
        == "VALIDATING"
    )
    assert (
        owner_value(
            test_database_url,
            "SELECT count(*) FROM approvals WHERE document_id = :id",
            {"id": document_id},
        )
        == 0
    )


async def test_case05_bookkeeper_cannot_view_dedicated_audit_log(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    """§12.4 case 5/privilege: BOOKKEEPER has no VIEW_AUDIT_LOG if a dedicated
    audit endpoint exists at runtime (T-5.3); absent that surface, skip."""
    api, _settings, _root = security_api
    spec = await api.get("/api/openapi.json")
    assert spec.status_code == 200, spec.text
    paths = [p for p in spec.json()["paths"] if "audit" in p.lower()]
    if not paths:
        pytest.skip(
            "No dedicated audit-log endpoint at runtime (T-5.3 absent from "
            "OpenAPI paths); BOOKKEEPER audit-view 403 is not applicable. "
            "Resource audit_trail fields remain tenant-scoped."
        )
    set_membership_role(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="BOOKKEEPER",
    )
    await enter_seeded(api, seeded_user)
    for path in paths:
        response = await api.get(
            path.format(audit_event_id="00000000-0000-0000-0000-000000000000")
            if "{" in path
            else path
        )
        assert response.status_code == 403, (path, response.text)


async def test_case06_expired_and_tampered_session_cannot_download(
    security_api: tuple[AsyncClient, Settings, Any],
    seeded_user: dict[str, str],
) -> None:
    """§12.4 case 6: an expired session cannot download a file."""
    api, settings, _root = security_api
    await enter_seeded(api, seeded_user)
    uploaded = await upload_pdf(api, seeded_user["client"])
    assert (await api.get(f"/api/documents/{uploaded['id']}/download")).status_code == 200

    expired_at = datetime.now(UTC) - timedelta(seconds=2 * settings.access_token_ttl_seconds)
    expired_token, _ = create_access_token(
        settings,
        user_id=uuid.UUID(seeded_user["user"]),
        session_id=uuid.uuid4(),
        tenant_id=uuid.UUID(seeded_user["tenant"]),
        role="OWNER",
        now=expired_at,
    )
    _set_access_cookie(api, expired_token)
    me = await api.get("/api/auth/me")
    assert me.status_code == 401, me.text
    download = await api.get(f"/api/documents/{uploaded['id']}/download")
    assert download.status_code == 401, download.text
    assert download.content != b"%PDF-1.7\nsecurity-suite\n"


async def test_tampered_and_garbage_tokens_are_rejected(
    security_api: tuple[AsyncClient, Settings, Any],
    seeded_user: dict[str, str],
) -> None:
    """§12.4 case 6 (extended): garbage and wrongly-signed access cookies -> 401."""
    api, settings, _root = security_api
    login = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login.status_code == 200, login.text
    await api.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    valid = _cookie_value(login, "lo_access")
    uploaded = await upload_pdf(api, seeded_user["client"])

    claims = decode_access_token(settings, valid)
    forged = jwt.encode(claims, "attacker-controlled-secret-key-0123456789", algorithm="HS256")

    for bad_token in ("not-a-jwt", "", forged, valid + "tampered"):
        _set_access_cookie(api, bad_token)
        response = await api.get(f"/api/documents/{uploaded['id']}/download")
        assert response.status_code == 401, (bad_token[:12], response.text)
        assert response.content != b"%PDF-1.7\nsecurity-suite\n"
        assert (await api.get("/api/auth/me")).status_code == 401

    _set_access_cookie(api, valid)
    assert (await api.get("/api/auth/me")).status_code == 200


async def test_unauthenticated_requests_are_rejected_everywhere(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
) -> None:
    """§12.4 case 6 (extended): no session at all -> 401 on protected routes."""
    api, _settings, _root = security_api
    for path in (
        "/api/auth/me",
        "/api/documents",
        "/api/clients",
        "/api/tasks",
        "/api/exceptions",
        "/api/members",
    ):
        response = await api.get(path)
        assert response.status_code == 401, (path, response.text)


async def test_case06_logged_out_access_token_must_be_rejected(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
) -> None:
    """§12.4 case 6 (extended): after logout revokes the session, replaying
    the pre-logout access cookie must be rejected with 401.

    NOTE (T-6.1 finding): this currently fails — ``get_principal`` validates
    only the JWT signature/expiry and never checks ``auth_sessions.revoked_at``
    for the token's ``sid``, so a logged-out access token stays usable until
    its 900s expiry. Kept asserting the secure behaviour; see task report.
    """
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    access_before = api.cookies.get("lo_access", domain="api.local")
    assert access_before
    assert (await api.post("/api/auth/logout")).status_code == 204
    _set_access_cookie(api, access_before)
    response = await api.get("/api/documents")
    assert response.status_code == 401, response.text
    assert (await api.get("/api/auth/me")).status_code == 401


async def test_revoked_membership_loses_access_immediately(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    """Session hardening: membership revoked mid-session -> 403 on tenant routes."""
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    owner_execute(
        test_database_url,
        "UPDATE memberships SET status = 'REVOKED' WHERE tenant_id = :t AND user_id = :u",
        {"t": seeded_user["tenant"], "u": seeded_user["user"]},
    )
    response = await api.get("/api/documents")
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "MEMBERSHIP_INACTIVE"
