#!/usr/bin/env bash
# Full local gate sequence. Must be green before any push.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "-> typecheck (python)"
uv run mypy backend apps

echo "-> typecheck (web)"
pnpm -C apps/web tsc --noEmit

echo "-> lint (python)"
uv run ruff format --check backend apps tests
uv run ruff check backend apps tests

echo "-> lint (web)"
pnpm -C apps/web biome check .

echo "-> unit tests"
uv run pytest -m "not integration and not e2e and not security and not eval"

echo "-> unit tests (web)"
pnpm -C apps/web test:unit

echo "All local gates green."
