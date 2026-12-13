"""Documents schema: composite tenant FKs, checks, RLS scoping."""

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import IntegrityError
from tests.support import app_engine_url

pytestmark = pytest.mark.integration

SHA = "a" * 64
SHA2 = "b" * 64


def _insert_document(
    conn: object,
    *,
    tenant_id: str,
    client_id: str | None = None,
    period_id: str | None = None,
    status: str = "RECEIVED",
    sha256: str = SHA,
    size: int = 1234,
    document_type: str | None = "PURCHASE_INVOICE",
) -> str:
    document_id = str(uuid.uuid4())
    conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO documents (id, tenant_id, client_id, period_id, document_type, "
            "status, original_filename, mime_type, storage_key, sha256, file_size_bytes) "
            "VALUES (:id, :tenant, :client, :period, :dtype, :status, 'bill.pdf', "
            "'application/pdf', :key, :sha, :size)"
        ),
        {
            "id": document_id,
            "tenant": tenant_id,
            "client": client_id,
            "period": period_id,
            "dtype": document_type,
            "status": status,
            "key": f"{tenant_id}/aa/{SHA}",
            "sha": sha256,
            "size": size,
        },
    )
    return document_id


@pytest.fixture()
def owner_engine(test_database_url: URL):
    engine = create_engine(test_database_url)
    yield engine
    engine.dispose()


def _insert_period(conn: object, *, tenant_id: str, client_id: str) -> str:
    period_id = str(uuid.uuid4())
    conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO accounting_periods (id, tenant_id, client_id, period_start, period_end) "
            "VALUES (:id, :t, :c, '2026-04-01', '2026-06-30')"
        ),
        {"id": period_id, "t": tenant_id, "c": client_id},
    )
    return period_id


def test_document_and_version_happy_path(
    owner_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with owner_engine.begin() as conn:
        document_id = _insert_document(
            conn, tenant_id=seeded_tenants["tenant_a"], client_id=seeded_tenants["client_a"]
        )
        conn.execute(
            text(
                "INSERT INTO document_versions "
                "(tenant_id, document_id, version_number, storage_key, sha256) "
                "VALUES (:t, :d, 1, :key, :sha)"
            ),
            {"t": seeded_tenants["tenant_a"], "d": document_id, "key": "k1", "sha": SHA},
        )
        row = conn.execute(
            text("SELECT status, source_channel FROM documents WHERE id = :id"),
            {"id": document_id},
        ).one()
    assert (row.status, row.source_channel) == ("RECEIVED", "WEB")


def test_document_cannot_reference_another_tenants_client(
    owner_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with pytest.raises(IntegrityError), owner_engine.begin() as conn:
        _insert_document(
            conn,
            tenant_id=seeded_tenants["tenant_a"],
            client_id=seeded_tenants["client_b"],
        )


def test_document_cannot_reference_another_tenants_period(
    owner_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with owner_engine.begin() as conn:
        period_b = _insert_period(
            conn, tenant_id=seeded_tenants["tenant_b"], client_id=seeded_tenants["client_b"]
        )
    with pytest.raises(IntegrityError), owner_engine.begin() as conn:
        _insert_document(
            conn,
            tenant_id=seeded_tenants["tenant_a"],
            client_id=seeded_tenants["client_a"],
            period_id=period_b,
        )


def test_document_with_own_tenant_period_is_accepted(
    owner_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with owner_engine.begin() as conn:
        period_a = _insert_period(
            conn, tenant_id=seeded_tenants["tenant_a"], client_id=seeded_tenants["client_a"]
        )
        document_id = _insert_document(
            conn,
            tenant_id=seeded_tenants["tenant_a"],
            client_id=seeded_tenants["client_a"],
            period_id=period_a,
        )
    assert document_id


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"status": "BOGUS"}, "ck_documents_status"),
        ({"sha256": "XYZ"}, "ck_documents_sha256_format"),
        ({"sha256": "A" * 64}, "ck_documents_sha256_format"),
        ({"size": 0}, "ck_documents_size_positive"),
    ],
)
def test_document_checks_reject_invalid_rows(
    owner_engine: Engine, seeded_tenants: dict[str, str], overrides: dict[str, object], match: str
) -> None:
    kwargs: dict[str, object] = {"tenant_id": seeded_tenants["tenant_a"]}
    kwargs.update(overrides)
    with pytest.raises(IntegrityError) as error, owner_engine.begin() as conn:
        _insert_document(conn, **kwargs)  # type: ignore[arg-type]
    assert match in str(error.value)


def test_version_cannot_reference_another_tenants_document(
    owner_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with owner_engine.begin() as conn:
        document_b = _insert_document(conn, tenant_id=seeded_tenants["tenant_b"])
    with pytest.raises(IntegrityError), owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO document_versions "
                "(tenant_id, document_id, version_number, storage_key, sha256) "
                "VALUES (:t, :d, 1, 'k', :sha)"
            ),
            {"t": seeded_tenants["tenant_a"], "d": document_b, "sha": SHA2},
        )


def test_version_number_unique_per_document(
    owner_engine: Engine, seeded_tenants: dict[str, str]
) -> None:
    with owner_engine.begin() as conn:
        document_id = _insert_document(conn, tenant_id=seeded_tenants["tenant_a"])
        conn.execute(
            text(
                "INSERT INTO document_versions "
                "(tenant_id, document_id, version_number, storage_key, sha256) "
                "VALUES (:t, :d, 1, 'k', :sha)"
            ),
            {"t": seeded_tenants["tenant_a"], "d": document_id, "sha": SHA},
        )
    with pytest.raises(IntegrityError), owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO document_versions "
                "(tenant_id, document_id, version_number, storage_key, sha256) "
                "VALUES (:t, :d, 1, 'k2', :sha)"
            ),
            {"t": seeded_tenants["tenant_a"], "d": document_id, "sha": SHA2},
        )


def test_app_role_rls_scopes_documents(
    test_database_url: URL, seeded_tenants: dict[str, str]
) -> None:
    owner = create_engine(test_database_url)
    with owner.begin() as conn:
        document_a = _insert_document(conn, tenant_id=seeded_tenants["tenant_a"])
        _insert_document(conn, tenant_id=seeded_tenants["tenant_b"], sha256=SHA2)
    owner.dispose()

    app_engine = create_engine(app_engine_url(test_database_url))
    with app_engine.connect() as conn, conn.begin():
        conn.execute(
            text("SELECT set_config('app.tenant_id', :t, true)"),
            {"t": seeded_tenants["tenant_a"]},
        )
        visible = [str(row[0]) for row in conn.execute(text("SELECT id FROM documents"))]
    app_engine.dispose()
    assert visible == [document_a]
