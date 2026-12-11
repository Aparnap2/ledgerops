"""Exceptions API (T-3.5): list/detail/resolve/dismiss/reopen/assign.

Exception rows are seeded through the owner engine (document + version +
run + extraction + validation run + exception) because creating them via
the validation pipeline is not under test here. The seeded owner is
``seeded_user`` (OWNER); a BOOKKEEPER member is added in the ``firm``
fixture so assigned-only and assign-permission rules can be exercised.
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
    _owner_execute(test_database_url, "DELETE FROM tasks WHERE tenant_id = :t", {"t": tenant})
    _owner_execute(test_database_url, "DELETE FROM exceptions WHERE tenant_id = :t", {"t": tenant})
    _owner_execute(
        test_database_url,
        "DELETE FROM validation_runs WHERE tenant_id = :t",
        {"t": tenant},
    )
    _owner_execute(test_database_url, "DELETE FROM extractions WHERE tenant_id = :t", {"t": tenant})
    _owner_execute(
        test_database_url, "DELETE FROM audit_events WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(
        test_database_url,
        "DELETE FROM memberships WHERE user_id = :u",
        {"u": bookkeeper_id},
    )
    _owner_execute(test_database_url, "DELETE FROM users WHERE id = :u", {"u": bookkeeper_id})


def _seed_exception(
    test_database_url: URL,
    *,
    tenant_id: str,
    client_id: str,
    code: str,
    severity: str = "MEDIUM",
    status: str = "OPEN",
    assignee_id: str | None = None,
) -> dict[str, str]:
    """Insert one exception (with its document chain) via the owner engine."""
    ids = {
        "id": str(uuid.uuid4()),
        "document_id": str(uuid.uuid4()),
        "document_version_id": str(uuid.uuid4()),
        "run_id": str(uuid.uuid4()),
        "extraction_id": str(uuid.uuid4()),
        "validation_run_id": str(uuid.uuid4()),
    }
    sha256 = hashlib.sha256(f"exceptions-api-{ids['document_id']}".encode()).hexdigest()
    storage_key = f"{tenant_id}/documents/{sha256}"
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO documents "
                    "(id, tenant_id, client_id, status, document_type, original_filename, "
                    " mime_type, storage_key, sha256, file_size_bytes) "
                    "VALUES (:id, :t, :c, 'REVIEW_REQUIRED', 'PURCHASE_INVOICE', 'bill.pdf', "
                    " 'application/pdf', :key, :sha, 1234)"
                ),
                {
                    "id": ids["document_id"],
                    "t": tenant_id,
                    "c": client_id,
                    "key": storage_key,
                    "sha": sha256,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO document_versions "
                    "(id, tenant_id, document_id, version_number, storage_key, sha256) "
                    "VALUES (:id, :t, :doc, 1, :key, :sha)"
                ),
                {
                    "id": ids["document_version_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "key": storage_key,
                    "sha": sha256,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO processing_runs "
                    "(id, tenant_id, document_id, document_version_id, status) "
                    "VALUES (:id, :t, :doc, :ver, 'SUCCEEDED')"
                ),
                {
                    "id": ids["run_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ver": ids["document_version_id"],
                },
            )
            conn.execute(
                text(
                    "INSERT INTO extractions "
                    "(id, tenant_id, document_id, document_version_id, run_id, provider, "
                    " model_name, prompt_version, schema_version, extracted_data, "
                    " confidence_data, processing_status) "
                    "VALUES (:id, :t, :doc, :ver, :run, 'stub', 'stub-fixture-v1', "
                    " 'stub-v1', 'extraction/v1', '{}'::jsonb, '{}'::jsonb, 'SUCCEEDED')"
                ),
                {
                    "id": ids["extraction_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ver": ids["document_version_id"],
                    "run": ids["run_id"],
                },
            )
            conn.execute(
                text(
                    "INSERT INTO validation_runs "
                    "(id, tenant_id, document_id, extraction_id, rule_set_version, result, results) "
                    "VALUES (:id, :t, :doc, :ext, 'rules/v1', 'FAILED', '{}'::jsonb)"
                ),
                {
                    "id": ids["validation_run_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ext": ids["extraction_id"],
                },
            )
            conn.execute(
                text(
                    "INSERT INTO exceptions "
                    "(id, tenant_id, document_id, extraction_id, validation_run_id, code, "
                    " severity, status, field, message, evidence, assignee_id) "
                    "VALUES (:id, :t, :doc, :ext, :run, :code, :severity, :status, "
                    " 'invoice_number', 'seeded finding', '{}'::jsonb, :assignee)"
                ),
                {
                    "id": ids["id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ext": ids["extraction_id"],
                    "run": ids["validation_run_id"],
                    "code": code,
                    "severity": severity,
                    "status": status,
                    "assignee": assignee_id,
                },
            )
    finally:
        engine.dispose()
    return ids


def _seed_owner_exception(
    test_database_url: URL, firm: dict[str, Any], **kwargs: Any
) -> dict[str, str]:
    return _seed_exception(
        test_database_url,
        tenant_id=firm["tenant"],
        client_id=firm["client"],
        **kwargs,
    )


async def _login(api: AsyncClient, email: str, password: str, tenant_id: str) -> None:
    login = await api.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": tenant_id})
    assert selected.status_code == 200, selected.text


async def _as_owner(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(api, firm["email"], firm["password"], firm["tenant"])


async def _as_bookkeeper(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(api, firm["bookkeeper_email"], firm["bookkeeper_password"], firm["tenant"])


async def _list_ids(api: AsyncClient, path: str, **params: Any) -> list[str]:
    response = await api.get(path, params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def test_list_filters_by_status_severity_assignee_and_document(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    open_unassigned = _seed_owner_exception(
        test_database_url, firm, code="LIST-OPEN", severity="MEDIUM", status="OPEN"
    )
    open_mine = _seed_owner_exception(
        test_database_url,
        firm,
        code="LIST-HIGH",
        severity="HIGH",
        status="OPEN",
        assignee_id=firm["user"],
    )
    resolved_bookkeeper = _seed_owner_exception(
        test_database_url,
        firm,
        code="LIST-RESOLVED",
        severity="LOW",
        status="RESOLVED",
        assignee_id=firm["bookkeeper_id"],
    )
    await _as_owner(api_client, firm)

    assert set(await _list_ids(api_client, "/api/exceptions", status="OPEN")) == {
        open_unassigned["id"],
        open_mine["id"],
    }
    assert await _list_ids(api_client, "/api/exceptions", severity="HIGH") == [open_mine["id"]]
    assert await _list_ids(api_client, "/api/exceptions", assignee_id="me") == [open_mine["id"]]
    assert await _list_ids(api_client, "/api/exceptions", assignee_id="unassigned") == [
        open_unassigned["id"]
    ]
    assert await _list_ids(api_client, "/api/exceptions", assignee_id=firm["bookkeeper_id"]) == [
        resolved_bookkeeper["id"]
    ]
    assert await _list_ids(
        api_client, "/api/exceptions", document_id=open_unassigned["document_id"]
    ) == [open_unassigned["id"]]


async def test_detail_includes_audit_trail_after_resolve(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_owner_exception(
        test_database_url,
        firm,
        code="DETAIL",
        severity="MEDIUM",
        status="IN_PROGRESS",
        assignee_id=firm["user"],
    )
    await _as_owner(api_client, firm)

    resolved = await api_client.post(
        f"/api/exceptions/{seeded['id']}/resolve", json={"note": "corrected"}
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "RESOLVED"
    assert resolved.json()["resolution_note"] == "corrected"

    detail = await api_client.get(f"/api/exceptions/{seeded['id']}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["code"] == "DETAIL"
    actions = [entry["action"] for entry in body["audit_trail"]]
    assert "exception.status_changed" in actions
    entry = next(e for e in body["audit_trail"] if e["action"] == "exception.status_changed")
    assert entry["actor_type"] == "USER"
    assert entry["actor_id"] == firm["user"]
    assert entry["after_data"]["status"] == "RESOLVED"


async def test_resolve_without_note_is_422(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_owner_exception(test_database_url, firm, code="NO-NOTE", status="IN_PROGRESS")
    await _as_owner(api_client, firm)

    missing = await api_client.post(f"/api/exceptions/{seeded['id']}/resolve", json={})
    assert missing.status_code == 422, missing.text
    assert missing.json()["error"]["code"] == "VALIDATION_ERROR"

    blank = await api_client.post(f"/api/exceptions/{seeded['id']}/resolve", json={"note": "   "})
    assert blank.status_code == 422, blank.text


async def test_resolve_by_non_assignee_bookkeeper_is_403(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_owner_exception(
        test_database_url,
        firm,
        code="ASSIGNED-OTHER",
        status="IN_PROGRESS",
        assignee_id=firm["user"],
    )
    await _as_bookkeeper(api_client, firm)

    response = await api_client.post(
        f"/api/exceptions/{seeded['id']}/resolve", json={"note": "trying"}
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"

    rows = _owner_rows(
        test_database_url,
        "SELECT status FROM exceptions WHERE id = :id",
        {"id": seeded["id"]},
    )
    assert rows[0]["status"] == "IN_PROGRESS"


async def test_resolve_unassigned_sets_assignee_to_actor(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_owner_exception(test_database_url, firm, code="UNASSIGNED", status="OPEN")
    await _as_bookkeeper(api_client, firm)

    response = await api_client.post(
        f"/api/exceptions/{seeded['id']}/resolve", json={"note": "handled"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "RESOLVED"
    assert body["assignee_id"] == firm["bookkeeper_id"]


async def test_dismiss_critical_is_409_but_medium_with_note_succeeds(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    critical = _seed_owner_exception(
        test_database_url,
        firm,
        code="CRITICAL-ONE",
        severity="CRITICAL",
        status="OPEN",
        assignee_id=firm["user"],
    )
    medium = _seed_owner_exception(
        test_database_url,
        firm,
        code="MEDIUM-ONE",
        severity="MEDIUM",
        status="OPEN",
        assignee_id=firm["user"],
    )
    await _as_owner(api_client, firm)

    refused = await api_client.post(
        f"/api/exceptions/{critical['id']}/dismiss", json={"note": "ignore it"}
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "CRITICAL_DISMISS_FORBIDDEN"

    dismissed = await api_client.post(
        f"/api/exceptions/{medium['id']}/dismiss", json={"note": "duplicate"}
    )
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json()["status"] == "DISMISSED"
    assert dismissed.json()["resolution_note"] == "duplicate"


async def test_reopen_succeeds_and_audits(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_owner_exception(
        test_database_url,
        firm,
        code="REOPEN-ME",
        status="RESOLVED",
        assignee_id=firm["user"],
    )
    await _as_owner(api_client, firm)

    reopened = await api_client.post(
        f"/api/exceptions/{seeded['id']}/reopen", json={"note": "regression"}
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["status"] == "OPEN"

    detail = await api_client.get(f"/api/exceptions/{seeded['id']}")
    assert detail.status_code == 200, detail.text
    actions = [entry["action"] for entry in detail.json()["audit_trail"]]
    assert "exception.status_changed" in actions


async def test_assign_by_non_manager_is_403(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_owner_exception(test_database_url, firm, code="ASSIGN-403")
    await _as_bookkeeper(api_client, firm)

    response = await api_client.patch(
        f"/api/exceptions/{seeded['id']}",
        json={"assignee_id": firm["bookkeeper_id"]},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_assign_to_non_member_is_422_and_owner_assign_succeeds(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_owner_exception(test_database_url, firm, code="ASSIGN-MEMBER")
    await _as_owner(api_client, firm)

    refused = await api_client.patch(
        f"/api/exceptions/{seeded['id']}", json={"assignee_id": str(uuid.uuid4())}
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "ASSIGNEE_NOT_MEMBER"

    assigned = await api_client.patch(
        f"/api/exceptions/{seeded['id']}",
        json={"assignee_id": firm["bookkeeper_id"]},
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["assignee_id"] == firm["bookkeeper_id"]


async def test_patch_status_transition(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_owner_exception(test_database_url, firm, code="PATCH-STATUS")
    await _as_owner(api_client, firm)

    started = await api_client.patch(
        f"/api/exceptions/{seeded['id']}", json={"status": "IN_PROGRESS"}
    )
    assert started.status_code == 200, started.text
    assert started.json()["status"] == "IN_PROGRESS"

    resolved = await api_client.patch(
        f"/api/exceptions/{seeded['id']}",
        json={"status": "RESOLVED", "resolution_note": "fixed via patch"},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "RESOLVED"
    assert resolved.json()["resolution_note"] == "fixed via patch"

    illegal = await api_client.patch(
        f"/api/exceptions/{seeded['id']}", json={"status": "IN_PROGRESS"}
    )
    assert illegal.status_code == 409, illegal.text
    assert illegal.json()["error"]["code"] == "INVALID_TRANSITION"


async def test_cross_tenant_detail_is_404_and_list_is_empty(
    api_client: AsyncClient,
    firm: dict[str, Any],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
) -> None:
    other = _seed_exception(
        test_database_url,
        tenant_id=seeded_tenants["tenant_b"],
        client_id=seeded_tenants["client_b"],
        code="OTHER-TENANT",
        severity="HIGH",
        status="OPEN",
    )
    await _as_owner(api_client, firm)

    detail = await api_client.get(f"/api/exceptions/{other['id']}")
    assert detail.status_code == 404, detail.text
    assert other["id"] not in detail.text

    assert await _list_ids(api_client, "/api/exceptions") == []
    assert await _list_ids(api_client, "/api/exceptions", document_id=other["document_id"]) == []


def _audit_count(test_database_url: URL, exception_id: str) -> int:
    rows = _owner_rows(
        test_database_url,
        "SELECT count(*) AS n FROM audit_events WHERE resource_id = :id",
        {"id": exception_id},
    )
    return int(rows[0]["n"])


def _exception_state(test_database_url: URL, exception_id: str) -> dict[str, Any]:
    rows = _owner_rows(
        test_database_url,
        "SELECT status, assignee_id FROM exceptions WHERE id = :id",
        {"id": exception_id},
    )
    return rows[0]


async def test_patch_status_by_non_assignee_bookkeeper_forbidden_and_unchanged(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    owned = _seed_owner_exception(
        test_database_url,
        firm,
        code="PATCH-OWNED",
        severity="HIGH",
        status="OPEN",
        assignee_id=firm["user"],
    )
    audits_before = _audit_count(test_database_url, owned["id"])

    await _as_bookkeeper(api_client, firm)
    response = await api_client.patch(
        f"/api/exceptions/{owned['id']}", json={"status": "IN_PROGRESS"}
    )

    # Visibility first: another user's assigned exception is a 404 here,
    # exactly as on GET detail (existence is not disclosed).
    assert response.status_code == 404, response.text
    state = _exception_state(test_database_url, owned["id"])
    assert state["status"] == "OPEN"
    assert _audit_count(test_database_url, owned["id"]) == audits_before


async def test_reopen_by_non_assignee_bookkeeper_forbidden_and_unchanged(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    owned = _seed_owner_exception(
        test_database_url,
        firm,
        code="REOPEN-OWNED",
        severity="MEDIUM",
        status="RESOLVED",
        assignee_id=firm["user"],
    )
    audits_before = _audit_count(test_database_url, owned["id"])

    await _as_bookkeeper(api_client, firm)
    response = await api_client.post(
        f"/api/exceptions/{owned['id']}/reopen", json={"note": "please redo"}
    )

    assert response.status_code == 403, response.text
    assert _exception_state(test_database_url, owned["id"])["status"] == "RESOLVED"
    assert _audit_count(test_database_url, owned["id"]) == audits_before


async def test_read_visibility_non_manager_sees_own_and_unassigned_only(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    unassigned = _seed_owner_exception(
        test_database_url, firm, code="VIS-UNASSIGNED", severity="LOW", status="OPEN"
    )
    mine = _seed_owner_exception(
        test_database_url,
        firm,
        code="VIS-MINE",
        severity="LOW",
        status="OPEN",
        assignee_id=firm["bookkeeper_id"],
    )
    theirs = _seed_owner_exception(
        test_database_url,
        firm,
        code="VIS-THEIRS",
        severity="LOW",
        status="OPEN",
        assignee_id=firm["user"],
    )

    await _as_bookkeeper(api_client, firm)
    visible = await _list_ids(api_client, "/api/exceptions")
    assert set(visible) == {unassigned["id"], mine["id"]}
    assert (await api_client.get(f"/api/exceptions/{theirs['id']}")).status_code == 404
    assert (await api_client.get(f"/api/exceptions/{mine['id']}")).status_code == 200

    # Managers still see everything.
    await _as_owner(api_client, firm)
    assert set(await _list_ids(api_client, "/api/exceptions")) == {
        unassigned["id"],
        mine["id"],
        theirs["id"],
    }
    assert (await api_client.get(f"/api/exceptions/{theirs['id']}")).status_code == 200


async def test_critical_dismiss_unassigned_leaves_assignee_and_audit_unchanged(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    critical = _seed_owner_exception(
        test_database_url,
        firm,
        code="CRITICAL-UNASSIGNED",
        severity="CRITICAL",
        status="OPEN",
    )
    audits_before = _audit_count(test_database_url, critical["id"])

    await _as_bookkeeper(api_client, firm)
    response = await api_client.post(
        f"/api/exceptions/{critical['id']}/dismiss", json={"note": "not needed"}
    )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "CRITICAL_DISMISS_FORBIDDEN"
    state = _exception_state(test_database_url, critical["id"])
    assert state["status"] == "OPEN"
    assert state["assignee_id"] is None
    assert _audit_count(test_database_url, critical["id"]) == audits_before


async def test_empty_patch_by_non_assignee_is_404_and_unchanged(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    owned = _seed_owner_exception(
        test_database_url,
        firm,
        code="PATCH-EMPTY",
        severity="HIGH",
        status="OPEN",
        assignee_id=firm["user"],
    )
    audits_before = _audit_count(test_database_url, owned["id"])

    await _as_bookkeeper(api_client, firm)
    response = await api_client.patch(f"/api/exceptions/{owned['id']}", json={})

    assert response.status_code == 404, response.text
    assert owned["id"] not in response.text
    state = _exception_state(test_database_url, owned["id"])
    assert state["status"] == "OPEN"
    assert _audit_count(test_database_url, owned["id"]) == audits_before


async def test_null_field_patch_by_non_assignee_is_404_and_unchanged(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    owned = _seed_owner_exception(
        test_database_url,
        firm,
        code="PATCH-NULL",
        severity="HIGH",
        status="OPEN",
        assignee_id=firm["user"],
    )
    audits_before = _audit_count(test_database_url, owned["id"])

    await _as_bookkeeper(api_client, firm)
    response = await api_client.patch(
        f"/api/exceptions/{owned['id']}",
        json={"status": None, "assignee_id": None, "resolution_note": None},
    )

    assert response.status_code == 404, response.text
    assert owned["id"] not in response.text
    state = _exception_state(test_database_url, owned["id"])
    assert state["status"] == "OPEN"
    assert str(state["assignee_id"]) == firm["user"]
    assert _audit_count(test_database_url, owned["id"]) == audits_before
