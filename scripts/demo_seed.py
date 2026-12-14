"""Seed the deterministic, synthetic LedgerOps demo tenant.

Everything here is **synthetic**: five hand-authored invoice payloads in
``demo/documents`` whose stub-extraction fixtures are committed in
``demo/fixtures/extraction.json`` (keyed by content SHA-256). Nothing
touches a real supplier document, a real customer, or an external API.

The seed produces the review scenarios a buyer is shown:

======================  ==============================================
document                expected outcome (stub provider)
======================  ==============================================
clean                   validation passes; ready for approval
missing-total           VAL-001 (required field missing)
total-mismatch          VAL-008 (grand total does not reconcile)
duplicate-original      first submission; clean on its own
duplicate-resubmitted   VAL-009 duplicate candidate (human decides)
======================  ==============================================

Usage::

    uv run python -m scripts.demo_seed
    uv run python -m scripts.demo_seed --api-base-url http://localhost:8010
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx
from sqlalchemy import create_engine, text

from backend.infrastructure.config import get_settings
from scripts.provision_firm import ProvisioningError, provision

DEMO_SLUG = "demo-firm"
DEMO_FIRM_NAME = "Demo Accounting LLP (synthetic)"
DEMO_OWNER_EMAIL = "owner@demo-firm.example"
DEMO_OWNER_NAME = "Demo Owner"

DEMO_DIR = Path("demo")
DOCUMENTS_DIR = DEMO_DIR / "documents"
FIXTURES_PATH = DEMO_DIR / "fixtures" / "extraction.json"

DEMO_CLIENTS = (
    "Acme Traders (synthetic)",
    "Bluepeak Retail (synthetic)",
    "Sunrise Papers (synthetic)",
)

# Upload order matters: the resubmitted copy must arrive *after* the original
# Sunrise invoice, otherwise there is nothing for it to duplicate.
UPLOAD_ORDER = (
    ("clean-purchase-invoice.pdf", "Acme Traders (synthetic)", "passes validation"),
    ("missing-total-invoice.pdf", "Acme Traders (synthetic)", "VAL-001 required field"),
    ("total-mismatch-invoice.pdf", "Bluepeak Retail (synthetic)", "VAL-008 total mismatch"),
    ("duplicate-original-invoice.pdf", "Sunrise Papers (synthetic)", "first submission"),
    (
        "duplicate-resubmitted-invoice.pdf",
        "Sunrise Papers (synthetic)",
        "VAL-009 duplicate candidate",
    ),
)


class DemoSeedError(Exception):
    pass


@dataclass(frozen=True)
class SeededDocument:
    filename: str
    document_id: str
    client: str
    expectation: str


DEMO_PASSWORD_FILE = Path(__file__).resolve().parents[1] / ".demo" / "demo-password"


def demo_password() -> str:
    """Demo-only password: env override first, else the persisted random one.

    Never a real credential. Raises when neither is available.
    """
    env = os.environ.get("DEMO_OWNER_PASSWORD")
    if env:
        return env
    if DEMO_PASSWORD_FILE.is_file():
        return DEMO_PASSWORD_FILE.read_text().strip()
    raise DemoSeedError(
        "demo password not found (set DEMO_OWNER_PASSWORD or run scripts/demo.sh up)"
    )


def ensure_demo_tenant(database_url_sync: str | None = None) -> tuple[str, str]:
    """Return ``(tenant_id, user_id)`` for the demo firm, provisioning if absent."""
    engine = create_engine(database_url_sync or get_settings().database_url_sync)
    try:
        with engine.connect() as conn:
            existing = conn.execute(
                text("SELECT id FROM tenants WHERE slug = :slug"), {"slug": DEMO_SLUG}
            ).first()
        if existing is None:
            result = provision(
                name=DEMO_FIRM_NAME,
                slug=DEMO_SLUG,
                owner_email=DEMO_OWNER_EMAIL,
                owner_name=DEMO_OWNER_NAME,
                password=demo_password(),
                engine=engine,
            )
            return result.tenant_id, result.user_id

        tenant_id = str(existing.id)
        with engine.connect() as conn:
            owner = conn.execute(
                text("SELECT id FROM users WHERE email = :email"), {"email": DEMO_OWNER_EMAIL}
            ).first()
        if owner is None:
            raise DemoSeedError(
                f"demo tenant {DEMO_SLUG!r} exists but {DEMO_OWNER_EMAIL!r} does not; "
                "run scripts/demo_reset.py --yes and seed again"
            )
        return tenant_id, str(owner.id)
    finally:
        engine.dispose()


def _login(client: httpx.Client) -> None:
    response = client.post(
        "/api/auth/login",
        json={"email": DEMO_OWNER_EMAIL, "password": demo_password()},
    )
    if response.status_code != 200:
        raise DemoSeedError(f"login failed ({response.status_code}): {response.text[:300]}")
    tenants = client.get("/api/auth/tenants")
    tenants.raise_for_status()
    selection = client.post("/api/auth/tenant", json={"tenant_id": tenants.json()[0]["id"]})
    if selection.status_code != 200:
        raise DemoSeedError(f"tenant selection failed ({selection.status_code})")


def _ensure_client(client: httpx.Client, legal_name: str) -> str:
    listing = client.get("/api/clients", params={"limit": 100})
    listing.raise_for_status()
    for item in listing.json().get("items", []):
        if item.get("legal_name") == legal_name:
            return str(item["id"])
    created = client.post("/api/clients", json={"legal_name": legal_name})
    if created.status_code != 201:
        raise DemoSeedError(f"client create failed ({created.status_code}): {created.text[:300]}")
    return str(created.json()["id"])


def seed(api_base_url: str) -> list[SeededDocument]:
    """Upload every demo document idempotently and return what was seeded."""
    missing = [name for name, _, _ in UPLOAD_ORDER if not (DOCUMENTS_DIR / name).exists()]
    if missing:
        raise DemoSeedError(f"missing demo documents: {', '.join(missing)}")

    seeded: list[SeededDocument] = []
    with httpx.Client(base_url=api_base_url.rstrip("/"), timeout=30.0) as client:
        health = client.get("/health")
        if health.status_code != 200:
            raise DemoSeedError(f"API is not healthy at {api_base_url}: {health.status_code}")
        _login(client)

        client_ids: dict[str, str] = {}
        for legal_name in DEMO_CLIENTS:
            client_ids[legal_name] = _ensure_client(client, legal_name)

        for filename, client_name, expectation in UPLOAD_ORDER:
            payload = (DOCUMENTS_DIR / filename).read_bytes()
            response = client.post(
                "/api/documents",
                data={"client_id": client_ids[client_name]},
                files={"file": (filename, payload, "application/pdf")},
                # Stable key => re-running the seed replays instead of
                # duplicating the demo workload.
                headers={"Idempotency-Key": f"demo-seed-{filename}"},
            )
            if response.status_code not in (201, 200):
                raise DemoSeedError(
                    f"upload of {filename} failed ({response.status_code}): {response.text[:300]}"
                )
            seeded.append(
                SeededDocument(
                    filename=filename,
                    document_id=str(response.json()["id"]),
                    client=client_name,
                    expectation=expectation,
                )
            )
    return seeded


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed the synthetic LedgerOps demo tenant.")
    parser.add_argument(
        "--api-base-url",
        default=os.environ.get("DEMO_API_BASE_URL", "http://localhost:8010"),
        help="API base URL (default: %(default)s)",
    )
    parser.add_argument(
        "--provision-only",
        action="store_true",
        help="create the demo firm/owner and exit without uploading",
    )
    args = parser.parse_args(argv)

    try:
        tenant_id, _user_id = ensure_demo_tenant()
        print(f"demo tenant ready: {DEMO_SLUG} ({tenant_id})")
        if args.provision_only:
            return 0
        seeded = seed(args.api_base_url)
    except (DemoSeedError, ProvisioningError, httpx.HTTPError) as exc:
        print(f"demo seed failed: {exc}", file=sys.stderr)
        return 1

    print(f"\nSeeded {len(seeded)} synthetic documents:")
    for item in seeded:
        print(f"  {item.filename:32s} {item.client:28s} -> {item.expectation}")
    print("\nOpen the web UI and sign in as:")
    print(f"  email:    {DEMO_OWNER_EMAIL}")
    print(f"  password: {demo_password()}")
    print(f"\nWorker fixture source: {FIXTURES_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
