"""Export the FastAPI OpenAPI schema for frontend type generation.

Run from the repo root:

    uv run python -m scripts.export_openapi

Writes ``apps/web/lib/api/openapi.json`` (regenerable, gitignored). Generate
TypeScript types with ``pnpm -C apps/web gen:api``.
"""

from __future__ import annotations

import json
from pathlib import Path

from apps.api.main import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT = REPO_ROOT / "apps" / "web" / "lib" / "api" / "openapi.json"


def main() -> None:
    spec = create_app().openapi()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUTPUT.relative_to(REPO_ROOT)} ({len(spec['paths'])} paths)")


if __name__ == "__main__":
    main()
