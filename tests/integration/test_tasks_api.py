"""Tasks API (T-3.5): create/idempotency, list/get, patch state machine.

The seeded owner is ``seeded_user`` (OWNER, holds MANAGE_USERS); a
BOOKKEEPER member is added in the ``firm`` fixture to exercise
assignee-or-manager patch rules. One test seeds a document+exception
chain through the owner engine to link tasks against.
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


def _owner_scalar(database_url: URL, sql: str, params: dict[str, Any]) -> Any:
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            return conn.execute(text(sql), params).scalar_one()
    finally:
        engine.dispose()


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
        test_database_url, "DELETE FROM validation_runs WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(test_database_url, "DELETE FROM extractions WHERE tenant_id = :t", {"t": tenant})
    _owner_execute(
        test_database_url, "DELETE FROM audit_events WHERE tenant_id = :t", {"t": tenant}
    )
    _owner_execute(
        test_database_url, "DELETE FROM memberships WHERE user_id = :u", {"u": bookkeeper_id}
    )
    _owner_execute(test_database_url, "DELETE FROM users WHERE id = :u", {"u": bookkeeper_id})


def _seed_document_and_exception(test_database_url: URL, firm: dict[str, Any]) -> dict[str, str]:
    """Seed a document chain plus one exception in the owner's tenant."""
    tenant_id = firm["tenant"]
    ids = {
        "document_id": str(uuid.uuid4()),
        "document_version_id": str(uuid.uuid4()),
        "run_id": str(uuid.uuid4()),
        "extraction_id": str(uuid.uuid4()),
        "validation_run_id": str(uuid.uuid4()),
        "exception_id": str(uuid.uuid4()),
    }
    sha256 = hashlib.sha256(f"tasks-api-{ids['document_id']}".encode()).hexdigest()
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
                    "c": firm["client"],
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
                    " severity, status, message, evidence) "
                    "VALUES (:id, :t, :doc, :ext, :run, 'TASK-LINK', 'MEDIUM', 'OPEN', "
                    " 'seeded finding', '{}'::jsonb)"
                ),
                {
                    "id": ids["exception_id"],
                    "t": tenant_id,
                    "doc": ids["document_id"],
                    "ext": ids["extraction_id"],
                    "run": ids["validation_run_id"],
                },
            )
    finally:
        engine.dispose()
    return ids


async def _login(api: AsyncClient, email: str, password: str, tenant_id: str) -> None:
    login = await api.post("/api/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    selected = await api.post("/api/auth/tenant", json={"tenant_id": tenant_id})
    assert selected.status_code == 200, selected.text


async def _as_owner(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(api, firm["email"], firm["password"], firm["tenant"])


async def _as_bookkeeper(api: AsyncClient, firm: dict[str, Any]) -> None:
    await _login(api, firm["bookkeeper_email"], firm["bookkeeper_password"], firm["tenant"])


async def _create_task(api: AsyncClient, **body: Any) -> Any:
    payload: dict[str, Any] = {"title": "Follow up"}
    payload.update(body)
    response = await api.post("/api/tasks", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def _patch_status(api: AsyncClient, task_id: str, status: str, **extra: Any) -> Any:
    return await api.patch(f"/api/tasks/{task_id}", json={"status": status, **extra})


async def _list_ids(api: AsyncClient, **params: Any) -> list[str]:
    response = await api.get("/api/tasks", params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def test_create_task_and_idempotent_replay(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    headers = {"Idempotency-Key": f"task-{uuid.uuid4().hex}"}
    body = {
        "title": "Chase supporting documents",
        "description": "Ask the client for the missing bill",
        "assignee_id": firm["bookkeeper_id"],
        "due_at": "2026-12-20T09:00:00Z",
    }

    first = await api_client.post("/api/tasks", json=body, headers=headers)
    assert first.status_code == 201, first.text
    created = first.json()
    assert created["title"] == "Chase supporting documents"
    assert created["status"] == "TODO"
    assert created["assignee_id"] == firm["bookkeeper_id"]
    assert created["created_by"] == firm["user"]
    assert created["cancelled_reason"] is None

    second = await api_client.post("/api/tasks", json=body, headers=headers)
    assert second.status_code == 201, second.text
    assert second.json()["id"] == created["id"]

    count = _owner_scalar(
        test_database_url,
        "SELECT count(*) FROM tasks WHERE tenant_id = :t AND title = :title",
        {"t": firm["tenant"], "title": "Chase supporting documents"},
    )
    assert count == 1
    audits = _owner_scalar(
        test_database_url,
        "SELECT count(*) FROM audit_events WHERE tenant_id = :t "
        "AND action = 'task.created' AND resource_id = :id",
        {"t": firm["tenant"], "id": created["id"]},
    )
    assert audits == 1


async def test_create_by_bookkeeper_is_403(api_client: AsyncClient, firm: dict[str, Any]) -> None:
    await _as_bookkeeper(api_client, firm)

    response = await api_client.post("/api/tasks", json={"title": "Nope"})
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_create_validation_for_assignee_and_links(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)

    not_member = await api_client.post(
        "/api/tasks", json={"title": "Bad assignee", "assignee_id": str(uuid.uuid4())}
    )
    assert not_member.status_code == 422, not_member.text
    assert not_member.json()["error"]["code"] == "ASSIGNEE_NOT_MEMBER"

    bad_document = await api_client.post(
        "/api/tasks", json={"title": "Bad document", "document_id": str(uuid.uuid4())}
    )
    assert bad_document.status_code == 404, bad_document.text

    bad_exception = await api_client.post(
        "/api/tasks", json={"title": "Bad exception", "exception_id": str(uuid.uuid4())}
    )
    assert bad_exception.status_code == 404, bad_exception.text


async def test_status_flow_for_assignee_and_illegal_transitions(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    task = await _create_task(api_client, assignee_id=firm["bookkeeper_id"])

    await _as_bookkeeper(api_client, firm)
    for target in ("IN_PROGRESS", "BLOCKED", "IN_PROGRESS", "DONE"):
        response = await _patch_status(api_client, task["id"], target)
        assert response.status_code == 200, (target, response.text)
        assert response.json()["status"] == target

    illegal = await _patch_status(api_client, task["id"], "TODO")
    assert illegal.status_code == 409, illegal.text
    assert illegal.json()["error"]["code"] == "INVALID_TRANSITION"

    await _as_owner(api_client, firm)
    fresh = await _create_task(api_client, title="Skip ahead")
    too_fast = await _patch_status(api_client, fresh["id"], "DONE")
    assert too_fast.status_code == 409, too_fast.text
    assert too_fast.json()["error"]["code"] == "INVALID_TRANSITION"


async def test_cancel_requires_reason_then_succeeds_with_reason(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    task = await _create_task(api_client, title="Maybe obsolete")

    refused = await _patch_status(api_client, task["id"], "CANCELLED")
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "VALIDATION_ERROR"

    cancelled = await _patch_status(
        api_client, task["id"], "CANCELLED", cancelled_reason="client withdrew request"
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "CANCELLED"
    assert cancelled.json()["cancelled_reason"] == "client withdrew request"


async def test_patch_assign_non_member_is_422_and_reassign_succeeds(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    task = await _create_task(api_client, title="Reassign me")

    refused = await api_client.patch(
        f"/api/tasks/{task['id']}", json={"assignee_id": str(uuid.uuid4())}
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "ASSIGNEE_NOT_MEMBER"

    assigned = await api_client.patch(
        f"/api/tasks/{task['id']}", json={"assignee_id": firm["bookkeeper_id"]}
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["assignee_id"] == firm["bookkeeper_id"]


async def test_patch_edits_require_assignee_or_manager(
    api_client: AsyncClient, firm: dict[str, Any]
) -> None:
    await _as_owner(api_client, firm)
    task = await _create_task(api_client, title="Owner's task", assignee_id=firm["user"])

    await _as_bookkeeper(api_client, firm)
    # Visibility precedes edit/status permission checks: another user's
    # assigned task is a 404 here, exactly as on GET detail.
    refused = await api_client.patch(f"/api/tasks/{task['id']}", json={"title": "Bookkeeper edit"})
    assert refused.status_code == 404, refused.text

    transition_refused = await _patch_status(api_client, task["id"], "IN_PROGRESS")
    assert transition_refused.status_code == 404, transition_refused.text

    await _as_owner(api_client, firm)
    edited = await api_client.patch(f"/api/tasks/{task['id']}", json={"title": "Renamed by owner"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["title"] == "Renamed by owner"


async def test_list_filters_and_get_detail(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    seeded = _seed_document_and_exception(test_database_url, firm)
    await _as_owner(api_client, firm)

    mine = await _create_task(
        api_client,
        title="Linked task",
        assignee_id=firm["user"],
        document_id=seeded["document_id"],
        exception_id=seeded["exception_id"],
    )
    unassigned = await _create_task(api_client, title="Unassigned task")
    booked = await _create_task(
        api_client, title="Bookkeeper task", assignee_id=firm["bookkeeper_id"]
    )
    started = await _patch_status(api_client, booked["id"], "IN_PROGRESS")
    assert started.status_code == 200, started.text

    detail = await api_client.get(f"/api/tasks/{mine['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["document_id"] == seeded["document_id"]
    assert detail.json()["exception_id"] == seeded["exception_id"]

    assert set(await _list_ids(api_client, status="TODO")) == {
        mine["id"],
        unassigned["id"],
    }
    assert await _list_ids(api_client, status="IN_PROGRESS") == [booked["id"]]
    assert await _list_ids(api_client, assignee_id="me") == [mine["id"]]
    assert await _list_ids(api_client, assignee_id="unassigned") == [unassigned["id"]]
    assert await _list_ids(api_client, document_id=seeded["document_id"]) == [mine["id"]]
    assert await _list_ids(api_client, exception_id=seeded["exception_id"]) == [mine["id"]]


async def test_cross_tenant_task_is_404(
    api_client: AsyncClient,
    firm: dict[str, Any],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
) -> None:
    other_task_id = str(uuid.uuid4())
    _owner_execute(
        test_database_url,
        "INSERT INTO tasks (id, tenant_id, title, status, created_by) "
        "VALUES (:id, :t, 'Other tenant task', 'TODO', :u)",
        {
            "id": other_task_id,
            "t": seeded_tenants["tenant_b"],
            "u": seeded_tenants["user_b"],
        },
    )
    try:
        await _as_owner(api_client, firm)

        detail = await api_client.get(f"/api/tasks/{other_task_id}")
        assert detail.status_code == 404, detail.text
        assert other_task_id not in detail.text

        patched = await api_client.patch(f"/api/tasks/{other_task_id}", json={"title": "Nope"})
        assert patched.status_code == 404, patched.text

        assert await _list_ids(api_client) == []
    finally:
        _owner_execute(test_database_url, "DELETE FROM tasks WHERE id = :id", {"id": other_task_id})


async def test_task_read_visibility_non_manager_sees_own_and_unassigned_only(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    theirs = await _create_task(api_client, title="Owner task", assignee_id=firm["user"])
    mine = await _create_task(
        api_client, title="Bookkeeper task", assignee_id=firm["bookkeeper_id"]
    )
    unassigned = await _create_task(api_client, title="Open task")

    await _as_bookkeeper(api_client, firm)
    visible = await _list_ids(api_client)
    assert set(visible) == {mine["id"], unassigned["id"]}
    assert (await api_client.get(f"/api/tasks/{theirs['id']}")).status_code == 404
    assert (await api_client.get(f"/api/tasks/{mine['id']}")).status_code == 200

    await _as_owner(api_client, firm)
    assert set(await _list_ids(api_client)) == {
        theirs["id"],
        mine["id"],
        unassigned["id"],
    }


async def test_empty_and_null_patch_by_non_assignee_are_404_and_unchanged(
    api_client: AsyncClient, firm: dict[str, Any], test_database_url: URL
) -> None:
    await _as_owner(api_client, firm)
    theirs = await _create_task(api_client, title="Owner only task", assignee_id=firm["user"])

    await _as_bookkeeper(api_client, firm)
    empty = await api_client.patch(f"/api/tasks/{theirs['id']}", json={})
    assert empty.status_code == 404, empty.text
    assert theirs["id"] not in empty.text

    null_fields = await api_client.patch(
        f"/api/tasks/{theirs['id']}",
        json={"status": None, "assignee_id": None, "title": None},
    )
    assert null_fields.status_code == 404, null_fields.text
    assert theirs["id"] not in null_fields.text

    await _as_owner(api_client, firm)
    after = await api_client.get(f"/api/tasks/{theirs['id']}")
    assert after.status_code == 200
    assert after.json()["status"] == "TODO"
    assert after.json()["title"] == "Owner only task"
