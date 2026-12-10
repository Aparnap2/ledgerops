"""Owner-privileged firm provisioning runs atomically."""

import uuid

import pytest
from scripts.provision_firm import ProvisioningError, provision
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.integration

PASSWORD = "a-very-long-password"


def _cleanup(database_url: URL, *, slug: str, email: str) -> None:
    engine = create_engine(database_url)
    with engine.begin() as conn:
        tenant = conn.execute(
            text("SELECT id FROM tenants WHERE slug = :slug"), {"slug": slug}
        ).first()
        if tenant is not None:
            conn.execute(text("DELETE FROM audit_events WHERE tenant_id = :id"), {"id": tenant.id})
            conn.execute(text("DELETE FROM memberships WHERE tenant_id = :id"), {"id": tenant.id})
            conn.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant.id})
        conn.execute(text("DELETE FROM users WHERE email = :email"), {"email": email})
    engine.dispose()


def test_provision_creates_tenant_owner_and_audit(test_database_url: URL) -> None:
    slug = f"firm-{uuid.uuid4().hex[:10]}"
    email = f"owner-{uuid.uuid4().hex[:8]}@example.com"

    result = provision(
        name="Acme Accounting",
        slug=slug,
        owner_email=email,
        owner_name="Asha Rao",
        password=PASSWORD,
        database_url=test_database_url.render_as_string(hide_password=False),
    )

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        tenant = conn.execute(
            text("SELECT name, status FROM tenants WHERE id = :id"), {"id": result.tenant_id}
        ).one()
        user = conn.execute(
            text("SELECT email, password_hash, is_active FROM users WHERE id = :id"),
            {"id": result.user_id},
        ).one()
        membership = conn.execute(
            text("SELECT role, status FROM memberships WHERE tenant_id = :t AND user_id = :u"),
            {"t": result.tenant_id, "u": result.user_id},
        ).one()
        audit = conn.execute(
            text(
                "SELECT action FROM audit_events "
                "WHERE tenant_id = :t AND action = 'firm.provisioned'"
            ),
            {"t": result.tenant_id},
        ).one_or_none()
    engine.dispose()

    assert tenant.name == "Acme Accounting"
    assert user.email == email
    assert user.password_hash and user.password_hash.startswith("$argon2id$")
    assert user.is_active is True
    assert (membership.role, membership.status) == ("OWNER", "ACTIVE")
    assert audit is not None and audit.action == "firm.provisioned"
    assert result.user_created is True

    _cleanup(test_database_url, slug=slug, email=email)


def test_duplicate_slug_fails_without_creating_an_owner(test_database_url: URL) -> None:
    slug = f"firm-{uuid.uuid4().hex[:10]}"
    first_email = f"owner-{uuid.uuid4().hex[:8]}@example.com"
    second_email = f"owner-{uuid.uuid4().hex[:8]}@example.com"
    url = test_database_url.render_as_string(hide_password=False)

    provision(
        name="First",
        slug=slug,
        owner_email=first_email,
        owner_name="One",
        password=PASSWORD,
        database_url=url,
    )
    with pytest.raises(IntegrityError):
        provision(
            name="Second",
            slug=slug,
            owner_email=second_email,
            owner_name="Two",
            password=PASSWORD,
            database_url=url,
        )

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        leftover = conn.execute(
            text("SELECT count(*) FROM users WHERE email = :email"), {"email": second_email}
        ).scalar_one()
    engine.dispose()
    assert leftover == 0  # the whole transaction rolled back

    _cleanup(test_database_url, slug=slug, email=first_email)


def test_short_password_is_rejected_before_the_database(test_database_url: URL) -> None:
    with pytest.raises(ProvisioningError, match="at least"):
        provision(
            name="Firm",
            slug=f"firm-{uuid.uuid4().hex[:10]}",
            owner_email="owner@example.com",
            owner_name="Owner",
            password="short",
            database_url=test_database_url.render_as_string(hide_password=False),
        )


def test_invited_passwordless_user_is_reused_and_given_a_password(
    test_database_url: URL,
) -> None:
    email = f"invited-{uuid.uuid4().hex[:8]}@example.com"
    slug = f"firm-{uuid.uuid4().hex[:10]}"

    engine = create_engine(test_database_url)
    with engine.begin() as conn:
        user_id = conn.execute(
            text("INSERT INTO users (email, full_name) VALUES (:e, 'Invited') RETURNING id"),
            {"e": email},
        ).scalar_one()
    engine.dispose()

    result = provision(
        name="Invited Firm",
        slug=slug,
        owner_email=email,
        owner_name="Invited",
        password=PASSWORD,
        database_url=test_database_url.render_as_string(hide_password=False),
    )

    assert result.user_created is False
    assert result.user_id == str(user_id)

    engine = create_engine(test_database_url)
    with engine.connect() as conn:
        stored = conn.execute(
            text("SELECT password_hash FROM users WHERE id = :id"), {"id": result.user_id}
        ).scalar_one()
    engine.dispose()
    assert stored is not None and stored.startswith("$argon2id$")

    _cleanup(test_database_url, slug=slug, email=email)
