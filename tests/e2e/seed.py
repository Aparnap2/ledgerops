"""Provision and tear down a throwaway firm for Playwright E2E.

Usage (from repo root):

    uv run python -m tests.e2e.seed setup    [path/to/firm.json]
    uv run python -m tests.e2e.seed teardown [path/to/firm.json]

The password is generated per run and written only to the JSON file (which
is gitignored); nothing secret is committed.
"""

from __future__ import annotations

import json
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any

from scripts.provision_firm import provision
from sqlalchemy import Engine, create_engine, text

from backend.infrastructure.config import get_settings

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = REPO_ROOT / "apps" / "web" / ".e2e" / "firm.json"


def setup(output: Path) -> dict[str, Any]:
    suffix = uuid.uuid4().hex[:8]
    credentials = {
        "slug": f"e2e-{suffix}",
        "email": f"e2e-owner-{suffix}@ledgerops.test",
        "password": secrets.token_urlsafe(24),
        "name": "LedgerOps E2E Firm",
    }
    result = provision(
        name=credentials["name"],
        slug=credentials["slug"],
        owner_email=credentials["email"],
        owner_name="E2E Owner",
        password=credentials["password"],
    )
    payload = {
        **credentials,
        "tenant_id": result.tenant_id,
        "user_id": result.user_id,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"E2E firm ready: {credentials['slug']} (tenant {result.tenant_id})")  # noqa: T201
    return payload


def teardown(path: Path) -> None:
    if not path.exists():
        print(f"No E2E credentials at {path}; nothing to tear down.")  # noqa: T201
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    engine: Engine = create_engine(get_settings().database_url_sync)
    try:
        with engine.begin() as conn:
            # Documents first: they hold RESTRICT FKs to clients/periods
            # (versions and processing runs cascade from documents).
            conn.execute(
                text("DELETE FROM outbox_events WHERE tenant_id = :t"),
                {"t": data["tenant_id"]},
            )
            conn.execute(
                text("DELETE FROM processed_events WHERE tenant_id = :t"),
                {"t": data["tenant_id"]},
            )
            # Post-Gate-V tables first (RESTRICT FKs to clients/documents/tenants).
            for table in (
                "follow_up_events",
                "follow_ups",
                "checklist_evidence",
                "checklist_items",
                "client_checklists",
                "checklist_template_items",
                "checklist_templates",
                "metric_snapshots",
                "provider_calls",
            ):
                conn.execute(
                    text(f"DELETE FROM {table} WHERE tenant_id = :t"),  # noqa: S608
                    {"t": data["tenant_id"]},
                )
            conn.execute(
                text("DELETE FROM documents WHERE tenant_id = :t"), {"t": data["tenant_id"]}
            )
            conn.execute(
                text("DELETE FROM accounting_periods WHERE tenant_id = :t"),
                {"t": data["tenant_id"]},
            )
            conn.execute(text("DELETE FROM clients WHERE tenant_id = :t"), {"t": data["tenant_id"]})
            conn.execute(
                text("DELETE FROM idempotency_keys WHERE tenant_id = :t"),
                {"t": data["tenant_id"]},
            )
            conn.execute(
                text("DELETE FROM audit_events WHERE tenant_id = :t"),
                {"t": data["tenant_id"]},
            )
            conn.execute(
                text("DELETE FROM memberships WHERE tenant_id = :t"),
                {"t": data["tenant_id"]},
            )
            conn.execute(text("DELETE FROM users WHERE email = :email"), {"email": data["email"]})
            conn.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": data["tenant_id"]})
    finally:
        engine.dispose()
    path.unlink(missing_ok=True)
    print(f"E2E firm removed: {data.get('slug')}")  # noqa: T201


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    mode = args[0] if args else "setup"
    output = Path(args[1]) if len(args) > 1 else DEFAULT_OUTPUT
    if mode == "setup":
        setup(output)
    elif mode == "teardown":
        teardown(output)
    else:
        print(f"unknown mode: {mode}", file=sys.stderr)  # noqa: T201
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
