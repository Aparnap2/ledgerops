"""§12.4 cases 1-3 and 12: cross-tenant IDOR, client mutation, search leakage.

Tenant B is a real second firm (``second_firm`` fixture) authenticated
through the same login/tenant-selection flow, so existence of Tenant A's
rows is never disclosed beyond a uniform 404.
"""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.engine import URL
from tests.security.conftest import (
    enter_firm,
    enter_seeded,
    owner_value,
    seed_exception_chain,
    set_membership_role,
    upload_pdf,
)

pytestmark = pytest.mark.security


async def test_case01_tenant_b_cannot_retrieve_tenant_a_document(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    second_firm: dict[str, str],
) -> None:
    """§12.4 case 1: Tenant A cannot retrieve Tenant B's document (both directions)."""
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    uploaded = await upload_pdf(api, seeded_user["client"])
    assert (await api.get(f"/api/documents/{uploaded['id']}")).status_code == 200

    await enter_firm(api, second_firm["email"], second_firm["password"], second_firm["tenant"])
    detail = await api.get(f"/api/documents/{uploaded['id']}")
    assert detail.status_code == 404, detail.text
    assert uploaded["id"] not in detail.text
    assert "bill.pdf" not in detail.text
    versions = await api.get(f"/api/documents/{uploaded['id']}/versions")
    assert versions.status_code == 404, versions.text
    review = await api.get(f"/api/documents/{uploaded['id']}/review-bundle")
    assert review.status_code == 404, review.text


async def test_case01_cross_tenant_task_exception_and_client_are_404(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    cleanup_seeded_tenant: dict[str, str],
    second_firm: dict[str, str],
    test_database_url: URL,
) -> None:
    """§12.4 case 1 (extended surfaces): Tenant B gets 404 for A's task/exception/client."""
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    created_task = await api.post("/api/tasks", json={"title": "Tenant A task"})
    assert created_task.status_code == 201, created_task.text
    task_id = created_task.json()["id"]
    exception = seed_exception_chain(
        test_database_url, tenant_id=seeded_user["tenant"], client_id=seeded_user["client"]
    )

    await enter_firm(api, second_firm["email"], second_firm["password"], second_firm["tenant"])
    for path in (
        f"/api/tasks/{task_id}",
        f"/api/exceptions/{exception['id']}",
        f"/api/clients/{seeded_user['client']}",
    ):
        response = await api.get(path)
        assert response.status_code == 404, (path, response.text)
    patched = await api.patch(f"/api/tasks/{task_id}", json={"title": "hijacked"})
    assert patched.status_code == 404, patched.text
    title = owner_value(
        test_database_url, "SELECT title FROM tasks WHERE id = :id", {"id": task_id}
    )
    assert title == "Tenant A task"


async def test_case02_tenant_a_cannot_change_tenant_b_client(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
) -> None:
    """§12.4 case 2: Tenant A cannot change Tenant B's client ID (or attach to it)."""
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    other_client = seeded_tenants["client_b"]

    patched = await api.patch(f"/api/clients/{other_client}", json={"legal_name": "Hijacked"})
    assert patched.status_code == 404, patched.text
    assert other_client not in patched.text
    deleted = await api.delete(f"/api/clients/{other_client}")
    assert deleted.status_code == 404, deleted.text
    periods = await api.post(
        f"/api/clients/{other_client}/periods",
        json={"period_start": "2026-04-01", "period_end": "2026-06-30"},
    )
    assert periods.status_code == 404, periods.text

    upload = await api.post(
        "/api/documents",
        files={"file": ("bill.pdf", b"%PDF-1.7\nx\n", "application/pdf")},
        data={"client_id": other_client},
    )
    assert upload.status_code == 404, upload.text

    name = owner_value(
        test_database_url,
        "SELECT legal_name FROM clients WHERE id = :id",
        {"id": other_client},
    )
    assert name == "Client B"


async def test_case03_client_user_cannot_view_another_client(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    test_database_url: URL,
) -> None:
    """§12.4 case 3: a CLIENT_USER cannot view another client (denied outright)."""
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    created = await api.post("/api/clients", json={"legal_name": "Other Client Ltd"})
    assert created.status_code == 201, created.text
    other_client_id = created.json()["id"]

    set_membership_role(
        test_database_url,
        tenant_id=seeded_user["tenant"],
        user_id=seeded_user["user"],
        role="CLIENT_USER",
    )
    await enter_seeded(api, seeded_user)

    detail = await api.get(f"/api/clients/{other_client_id}")
    assert detail.status_code == 403, detail.text
    assert other_client_id not in detail.text
    listing = await api.get("/api/clients")
    assert listing.status_code == 403, listing.text
    assert "Other Client Ltd" not in listing.text


async def test_case12_cross_tenant_search_returns_no_foreign_records(
    security_api: tuple[AsyncClient, Any, Any],
    seeded_user: dict[str, str],
    seeded_tenants: dict[str, str],
    test_database_url: URL,
) -> None:
    """§12.4 case 12: cross-tenant search queries return no foreign records."""
    api, _settings, _root = security_api
    await enter_seeded(api, seeded_user)
    await upload_pdf(api, seeded_user["client"])
    foreign_exception = seed_exception_chain(
        test_database_url,
        tenant_id=seeded_tenants["tenant_b"],
        client_id=seeded_tenants["client_b"],
        code="FOREIGN-SEARCH",
    )

    by_name = await api.get("/api/clients", params={"q": "Client B"})
    assert by_name.status_code == 200, by_name.text
    assert by_name.json()["items"] == []
    assert seeded_tenants["client_b"] not in by_name.text

    by_client = await api.get("/api/documents", params={"client_id": seeded_tenants["client_b"]})
    assert by_client.status_code == 200, by_client.text
    assert by_client.json()["items"] == []
    assert seeded_tenants["client_b"] not in by_client.text

    by_document = await api.get(
        "/api/exceptions", params={"document_id": foreign_exception["document_id"]}
    )
    assert by_document.status_code == 200, by_document.text
    assert by_document.json()["items"] == []
    assert foreign_exception["id"] not in by_document.text

    tasks = await api.get("/api/tasks", params={"document_id": foreign_exception["document_id"]})
    assert tasks.status_code == 200, tasks.text
    assert tasks.json()["items"] == []
