"""§12.4 cases 1 (DB/RLS), 10 and 11: audit immutability, log leakage, RLS context."""

import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import structlog
from httpx import AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import DBAPIError
from tests.security.conftest import enter_seeded, owner_execute, owner_value, upload_pdf
from tests.support import app_engine_url

pytestmark = pytest.mark.security


@pytest.fixture()
def app_engine(test_database_url: URL) -> Iterator[Engine]:
    engine = create_engine(app_engine_url(test_database_url))
    yield engine
    engine.dispose()


def _insert_document(test_database_url: URL, *, tenant_id: str, marker: str) -> str:
    document_id = str(uuid.uuid4())
    sha = uuid.uuid4().hex + uuid.uuid4().hex
    owner_execute(
        test_database_url,
        "INSERT INTO documents "
        "(id, tenant_id, original_filename, mime_type, storage_key, sha256, file_size_bytes) "
        "VALUES (:id, :t, :name, 'application/pdf', :key, :sha, 10)",
        {
            "id": document_id,
            "t": tenant_id,
            "name": f"{marker}.pdf",
            "key": f"{tenant_id}/documents/{sha}",
            "sha": sha[:64],
        },
    )
    return document_id


def test_case01_rls_documents_without_and_with_tenant_context(
    app_engine: Engine, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    """§12.4 case 1 (DB layer): app role with no context sees zero documents;
    with tenant A context it sees only A's document, never B's."""
    doc_a = _insert_document(test_database_url, tenant_id=seeded_tenants["tenant_a"], marker="a")
    doc_b = _insert_document(test_database_url, tenant_id=seeded_tenants["tenant_b"], marker="b")

    with app_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM documents")).scalar_one() == 0

    with app_engine.connect() as conn, conn.begin():
        conn.execute(text("SELECT set_config('app.tenant_id', '', true)"))
        assert conn.execute(text("SELECT count(*) FROM documents")).scalar_one() == 0

    with app_engine.connect() as conn, conn.begin():
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"),
            {"t": seeded_tenants["tenant_a"]},
        )
        ids = [str(row) for row in conn.execute(text("SELECT id FROM documents")).scalars()]
    assert ids == [doc_a]

    with app_engine.connect() as conn, conn.begin():
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"),
            {"t": seeded_tenants["tenant_b"]},
        )
        ids = [str(row) for row in conn.execute(text("SELECT id FROM documents")).scalars()]
    assert ids == [doc_b]


def test_case10_app_role_cannot_update_or_delete_audit_events(
    app_engine: Engine, seeded_tenants: dict[str, str], test_database_url: URL
) -> None:
    """§12.4 case 10: audit records cannot be altered by ordinary users."""
    audit_id = str(uuid.uuid4())
    owner_execute(
        test_database_url,
        "INSERT INTO audit_events "
        "(id, tenant_id, actor_type, actor_id, action, resource_type, resource_id) "
        "VALUES (:id, :t, 'USER', :u, 'document.uploaded', 'document', :rid)",
        {
            "id": audit_id,
            "t": seeded_tenants["tenant_a"],
            "u": seeded_tenants["user_a"],
            "rid": str(uuid.uuid4()),
        },
    )

    def _set_context(conn: Any) -> None:
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"),
            {"t": seeded_tenants["tenant_a"]},
        )

    for statement in (
        "UPDATE audit_events SET action = 'forged' WHERE id = :id",
        "DELETE FROM audit_events WHERE id = :id",
        "TRUNCATE audit_events",
    ):
        with pytest.raises(DBAPIError) as excinfo, app_engine.begin() as conn:
            _set_context(conn)
            conn.execute(text(statement), {"id": audit_id})
        message = str(excinfo.value).lower()
        assert "permission denied" in message or "immutable" in message, message

    action = owner_value(
        test_database_url, "SELECT action FROM audit_events WHERE id = :id", {"id": audit_id}
    )
    assert action == "document.uploaded"


async def test_case10_no_api_surface_mutates_audit_events(
    security_api: tuple[AsyncClient, Any, Any], seeded_user: dict[str, str]
) -> None:
    """§12.4 case 10 (API layer): there is no audit-mutation endpoint."""
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    await upload_pdf(api, seeded_user["client"])
    spec = await api.get("/api/openapi.json")
    assert spec.status_code == 200, spec.text
    mutating = [
        path
        for path, operations in spec.json()["paths"].items()
        if "audit" in path.lower()
        and any(m in operations for m in ("post", "patch", "put", "delete"))
    ]
    assert mutating == []
    response = await api.patch(f"/api/audit-events/{uuid.uuid4()}", json={"action": "forged"})
    assert response.status_code in {404, 405}, response.text


class _CollectingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


_LOGGED_OUT_OF_SCOPE = (
    "backend.application.services.auth",
    "backend.infrastructure.storage.local",
    "apps.api.errors",
    "apps.api.middleware.request_context",
    "backend.application.services.audit",
)


@pytest.fixture()
def captured_logs() -> Iterator[list[str]]:
    handler = _CollectingHandler()
    loggers = [logging.getLogger(name) for name in _LOGGED_OUT_OF_SCOPE]
    loggers.append(logging.getLogger())
    for logger in loggers:
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.disabled = False
    try:
        yield handler.messages
    finally:
        for logger in loggers:
            logger.removeHandler(handler)
        # root level was overwritten by create_app's basicConfig; INFO is safe.
        logging.getLogger().setLevel(logging.INFO)


async def test_case11_secrets_never_appear_in_application_logs(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    captured_logs: list[str],
) -> None:
    """§12.4 case 11: sensitive information is not exposed in application logs."""
    api, _settings, _root = security_api
    wrong_password = "definitely-wrong-password-xyz"
    failed = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": wrong_password},
    )
    assert failed.status_code == 401, failed.text

    login = await api.post(
        "/api/auth/login",
        json={"email": seeded_user["email"], "password": seeded_user["password"]},
    )
    assert login.status_code == 200, login.text

    def _cookie(name: str) -> str:
        header = next(h for h in login.headers.get_list("set-cookie") if h.startswith(f"{name}="))
        return header.split(";", 1)[0].split("=", 1)[1]

    access_token = _cookie("lo_access")
    refresh_token = _cookie("lo_refresh")
    assert access_token and refresh_token and access_token != refresh_token

    await api.post("/api/auth/tenant", json={"tenant_id": seeded_user["tenant"]})
    tenant_access = api.cookies.get("lo_access", domain="api.local") or access_token
    api.cookies.delete("lo_access", domain="api.local", path="/")
    me = await api.get("/api/auth/me", headers={"Authorization": f"Bearer {tenant_access}"})
    assert me.status_code == 200, me.text
    api.cookies.set("lo_access", tenant_access, domain="api.local", path="/")
    uploaded = await upload_pdf(api, seeded_user["client"])
    download = await api.get(f"/api/documents/{uploaded['id']}/download")
    assert download.status_code == 200, download.text

    # Direct probe: even if a caller passes secrets as log fields, the
    # configured structlog redaction processor must mask them in output.
    structlog.get_logger("security.tests").info(
        "security.probe",
        password=seeded_user["password"],
        authorization=f"Bearer {tenant_access}",
        refresh_token=refresh_token,
    )

    combined = "\n".join(captured_logs)
    # Non-tautology guard: the real auth/upload events were actually captured.
    assert "auth.login_failed" in combined, combined[:2000]
    assert "auth.login_succeeded" in combined, combined[:2000]
    assert "storage.put" in combined or "audit.recorded" in combined, combined[:2000]
    assert "security.probe" in combined, combined[:2000]

    for secret in (
        seeded_user["password"],
        wrong_password,
        access_token,
        tenant_access,
        refresh_token,
        f"Bearer {tenant_access}",
    ):
        assert secret not in combined
    assert "***REDACTED***" in combined
