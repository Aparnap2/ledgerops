# LedgerOps

![Purchase-invoice workflow: intake, extraction, validation, human review, approval, export, with an exception queue and an append-only audit trail](docs/diagrams/purchase-invoice-workflow.svg)

Multi-client document workflow orchestration for accounting firms: intake,
classification, extraction, deterministic validation, exception handling,
human approval, and an append-only audit trail.

**Status:** engineering foundation complete and merged — tag
`v0.1.0-engineering-foundation`. The product is a **pilot-scope workflow
only**:

- **Not production-ready, and not advertised as such.** Extraction accuracy
  on real documents is **unproven**; thresholds are frozen but the
  representative corpus is still pending (`docs/DOCUMENT_INTELLIGENCE_EVALUATION.md`).
- **Human approval is mandatory** for every financial decision; there is no
  automated approval path.
- `OCR_PROVIDER=tesseract` is the default; LiteParse is an opt-in internal
  adapter, not a buyer-facing feature.
- Scope, supported document population and out-of-scope list:
  `docs/PRODUCT_SCOPE.md`. The commercial pilot definition:
  `docs/PILOT_GUIDE.md`.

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

## Demo (synthetic, offline)

```bash
scripts/demo.sh up     # infra + migrations + demo firm + 5 invoices + web
```

Seeds five synthetic purchase invoices covering the happy path, a missing
required field, a total mismatch and a duplicate pair, then serves the app
at <http://localhost:3010>. No paid API and no real document is involved;
the demo uses its own ports and volumes and never touches dev data. Walk
through it with `docs/DEMO_WALKTHROUGH.md`; wipe it with
`scripts/demo.sh reset`.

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

## Documentation map

- **What the product is / is not:** `docs/PRODUCT_SCOPE.md`
- **Pilot offer and decision gate:** `docs/PILOT_GUIDE.md` (+ measurement rules in `docs/PILOT_PLAN.md`)
- **What accuracy evidence exists:** `docs/DOCUMENT_INTELLIGENCE_EVALUATION.md`
- **Data integrity rules:** `docs/DATA_INTEGRITY_ARCHITECTURE.md`
- **Deployment / CI:** `docs/DEPLOYMENT_CI.md`; **operations:** `docs/RUNBOOK.md`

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
