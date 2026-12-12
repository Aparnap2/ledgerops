"""Provision a firm and its first owner in one transaction.

This runs with the migration-owner role, never the application role, so the
application role no longer needs blanket INSERT on ``tenants`` or ``users``.

Usage::

    uv run python -m scripts.provision_firm \\
        --name "Acme Accounting" --slug acme \\
        --owner-email owner@acme.example --owner-name "Asha Rao"

The password is read from ``--password`` or prompted for. Passing a password
on the command line leaks it into shell history, so prefer the prompt.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from dataclasses import dataclass

from sqlalchemy import Engine, create_engine, text

from backend.application.security.passwords import hash_password
from backend.infrastructure.config import get_settings

MIN_PASSWORD_LENGTH = 12


@dataclass(frozen=True)
class Provisioned:
    tenant_id: str
    user_id: str
    membership_id: str
    user_created: bool


class ProvisioningError(Exception):
    pass


def provision(
    *,
    name: str,
    slug: str,
    owner_email: str,
    owner_name: str,
    password: str,
    database_url: str | None = None,
    engine: Engine | None = None,
) -> Provisioned:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ProvisioningError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    email = owner_email.strip().lower()
    if "@" not in email:
        raise ProvisioningError("owner email is not valid")

    owned_engine = engine is None
    active_engine = engine or create_engine(database_url or get_settings().database_url_sync)
    try:
        with active_engine.begin() as conn:
            tenant_id = conn.execute(
                text("INSERT INTO tenants (name, slug) VALUES (:name, :slug) RETURNING id"),
                {"name": name.strip(), "slug": slug.strip()},
            ).scalar_one()

            existing = conn.execute(
                text("SELECT id, password_hash FROM users WHERE email = :email"),
                {"email": email},
            ).first()

            if existing is None:
                user_id = conn.execute(
                    text(
                        "INSERT INTO users (email, full_name, password_hash) "
                        "VALUES (:email, :name, :hash) RETURNING id"
                    ),
                    {"email": email, "name": owner_name.strip(), "hash": hash_password(password)},
                ).scalar_one()
                user_created = True
            else:
                user_id = existing.id
                user_created = False
                if existing.password_hash is None:
                    # An invited-but-passwordless user: let the owner take over.
                    conn.execute(
                        text("UPDATE users SET password_hash = :hash WHERE id = :id"),
                        {"hash": hash_password(password), "id": str(user_id)},
                    )

            already_member = conn.execute(
                text(
                    "SELECT 1 FROM memberships WHERE tenant_id = :tenant_id AND user_id = :user_id"
                ),
                {"tenant_id": str(tenant_id), "user_id": str(user_id)},
            ).first()
            if already_member is not None:
                raise ProvisioningError("user is already a member of this firm")

            membership_id = conn.execute(
                text(
                    "INSERT INTO memberships (tenant_id, user_id, role, status) "
                    "VALUES (:tenant_id, :user_id, 'OWNER', 'ACTIVE') RETURNING id"
                ),
                {"tenant_id": str(tenant_id), "user_id": str(user_id)},
            ).scalar_one()

            conn.execute(
                text(
                    "INSERT INTO audit_events "
                    "(tenant_id, actor_type, action, resource_type, resource_id, after_data) "
                    "VALUES (:tenant_id, 'SYSTEM', 'firm.provisioned', 'tenant', :tenant_id, "
                    "        CAST(:after AS jsonb))"
                ),
                {
                    "tenant_id": str(tenant_id),
                    "after": json.dumps({"slug": slug, "owner_email": email}),
                },
            )
    finally:
        if owned_engine:
            active_engine.dispose()

    return Provisioned(
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        membership_id=str(membership_id),
        user_created=user_created,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision a firm and its first owner.")
    parser.add_argument("--name", required=True, help="Firm display name")
    parser.add_argument("--slug", required=True, help="Unique firm slug")
    parser.add_argument("--owner-email", required=True)
    parser.add_argument("--owner-name", required=True)
    parser.add_argument("--password", help="Owner password (omit to be prompted)")
    args = parser.parse_args(argv)

    password = args.password
    if not password:
        password = getpass.getpass("Owner password: ")
        if password != getpass.getpass("Confirm password: "):
            print("Passwords do not match.", file=sys.stderr)
            return 2

    try:
        result = provision(
            name=args.name,
            slug=args.slug,
            owner_email=args.owner_email,
            owner_name=args.owner_name,
            password=password,
        )
    except Exception as exc:
        print(f"Provisioning failed: {exc}", file=sys.stderr)
        return 1

    status = "created" if result.user_created else "reused"
    print(f"Provisioned firm {result.tenant_id} with owner {result.user_id} ({status}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
