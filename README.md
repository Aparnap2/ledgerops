# LedgerOps

Multi-client document workflow orchestration for accounting firms: intake,
classification, extraction, deterministic validation, exception handling,
human approval, and an append-only audit trail.

**Status:** M0–M6 implemented; Gate D1 approved, Gate D2 engineering complete pending founder sign-off. Pilot workflow scope only — not production-certified, and extraction accuracy on real documents is not yet proven (see `docs/DATA_INTEGRITY_ARCHITECTURE.md`). Human approval remains mandatory for every financial decision.

## Stack

- **API/worker:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Celery + Redis
- **Web:** Next.js 16 (App Router), TypeScript, Tailwind 4, TanStack Query
- **Data:** PostgreSQL 17, S3-compatible object storage (RustFS locally)
- **Tooling:** `uv` (Python), `pnpm` (JS/TS), Ruff, mypy strict, Biome

Everything runs locally. No paid services and no external AI API are required.

## Quickstart

```bash
cp .env.example .env
make up          # postgres:5434, redis:6381, object store:9002 (console 9003)
make install     # uv sync + pnpm install
make db-migrate  # apply alembic migrations
make db-roles    # activate the least-privilege app role
make gates       # typecheck + lint + unit tests
```

Run the API and web app:

```bash
uv run uvicorn apps.api.main:app --reload --port 8000
pnpm -C apps/web dev
```

- API health: <http://localhost:8000/health>
- API docs: <http://localhost:8000/api/docs>
- Web: <http://localhost:3000>
- Object-store console: <http://localhost:9003>

## Layout

```text
apps/api        FastAPI application
apps/worker     Celery workers
apps/web        Next.js application
backend/        domain, application, infrastructure, validation
contracts/      extraction, API and event contracts
migrations/     Alembic chain (single owner)
tests/          unit, integration, security, e2e, fixtures
evals/          AI evaluation harness (separate from the dev loop)
docs/           product and engineering documentation
```

## Gates

`make gates` runs, in order: mypy, `tsc --noEmit`, Ruff format + lint,
Biome, and unit tests. Integration and security suites are separate
(`make test-integration`) because they need the Docker services.

Never push on red. Never commit with `--no-verify`.

## Guardrails

- Tenant identity comes from the authenticated membership, never a request body.
- Money is `Decimal` end to end; no floats in the financial path.
- AI output is a candidate, never an approval or an accounting decision.
- Duplicate candidates are flagged for humans, never auto-deleted.
- Audit events are append-only and written in the same transaction as the change.
