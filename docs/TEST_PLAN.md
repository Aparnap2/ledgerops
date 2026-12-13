# LedgerOps Test Plan

_Purpose: which suite proves what, which gate phase it belongs to, and
how CI mirrors the local sequence. CI/deploy mechanics (jobs, secrets,
branch protection) are specified in [DEPLOYMENT_CI.md](DEPLOYMENT_CI.md) —
this page is the suite map and the determinism rules, not a second copy
of the workflow spec. Actions results for the current PR: green on head `67f4803`
(typecheck/lint/unit/web-unit/integration+security/e2e pass; deploy template skipped by design)._

## Suite map

| Suite | Location | Marker | Gate phase | What it proves |
|---|---|---|---|---|
| Unit (Python) | `tests/unit/` (23 files) | default (no marker needed) | Phase 1 UNIT | state machines, VAL rules + engine determinism, duplicate scoring, RBAC matrix, tokens/passwords, ROI math, config validation, eval metrics, error envelope |
| Unit (web) | `apps/web/**/*.test.ts` (vitest, `pnpm test:unit`) | — | Phase 1 UNIT | API client, error mapping, auth helpers |
| Integration | `tests/integration/` (40 files incl. migrations, RLS-backed API flows, and the 3 chaos files below) | `integration` | Phase 3 INTEGRATION | real Postgres + RLS + app role, upload→outbox→worker→audit, approvals/exports, follow-ups, kill switch, observability |
| Chaos / failure-path | `tests/integration/chaos/` (`test_api_chaos.py`, `test_pipeline_chaos.py`, `test_provider_chaos.py`) | `integration` | Phase 3 INTEGRATION | spec §12.3 invariants: storage-down leaves no orphans, worker crash mid-pipeline resumes without re-classifying/re-extracting, duplicate delivery fenced to one owner, invalid JSON fails document with no extraction, rollback atomicity, export outage keeps document APPROVED, duplicate email response closes once, OCR timeout bounded |
| Security | `tests/security/` (T-6.1, `a591c0f`) | `security` | Phase 3 INTEGRATION (security-tenant) | all 12 spec §12.4 cases + app-role privilege/RLS foundation tests — map in [SECURITY.md](SECURITY.md) |
| E2E | `apps/web/e2e/*.spec.ts` (Playwright, chromium) | `e2e` | Phase 3 INTEGRATION (browser) | vertical slice in a real browser: login→client→upload→review→approve→export, exceptions, checklists/follow-ups, reporting pages |
| Evals | `evals/` + `tests/unit/test_evals.py` | `eval` (harness only) | Phase 4 EVAL | stub-fixture fidelity of the gold harness — **not** production accuracy (see [AI_EVALUATION.md](AI_EVALUATION.md)) |

Markers are declared in `pyproject.toml` (`--strict-markers`):
`integration`, `security`, `e2e`, `eval`. Contract-style cassette tests
(provider payloads) live under integration (`tests/fixtures/cassettes/openrouter/`).

## Local gate sequence (`scripts/gates.sh` — source of truth)

```bash
uv run mypy backend apps                      # typecheck (python)
pnpm -C apps/web tsc --noEmit                 # typecheck (web)
uv run ruff format --check backend apps tests # lint/format (python)
uv run ruff check backend apps tests
pnpm -C apps/web biome check .                # lint (web)
uv run pytest -m "not integration and not e2e and not security and not eval"
pnpm -C apps/web test:unit
```

Integration/security/e2e are **not** in `gates.sh`; they run per task
phase against the compose stack (Postgres/Redis/RustFS/Mockoon) and in CI
(see below). No commit on red; CI must never be the first to discover a
failure.

## CI mapping (summary — normative detail in DEPLOYMENT_CI.md)

`.github/workflows/ci.yml` mirrors `gates.sh` plus stages it cannot cover:
`Typecheck`, `Lint`, `Unit tests`, `Web unit tests` (parallel) →
`Integration + security tests` (needs typecheck+lint; explicit
`alembic upgrade head`, then `pytest tests/integration tests/security`
against real Postgres/RLS) → `E2E tests` (needs integration; compose
backing services + `scripts.bootstrap_roles`, Playwright drives
API/beat/worker/production web build itself) → `Deploy (production
template)` (main-push only, needs all five). `.github/workflows/nightly-eval.yml`
runs the stub gold eval on cron/manual dispatch and uploads the report
artifact. Known non-mechanical mirrors (unit job still gets a Postgres
service because a session fixture migrates a test DB; RustFS/Mockoon are
started from compose, not GH services) are documented in
[DEPLOYMENT_CI.md](DEPLOYMENT_CI.md) §"Gates that cannot be mirrored mechanically".

## Determinism rules

- **Stub by default, env scrubbed:** an autouse fixture
  (`tests/conftest.py:_scrub_ai_provider_env`) forces `AI_PROVIDER=stub`,
  deletes `OPENROUTER_API_KEY`, and clears cached settings around every
  test — a developer `.env` selecting a live provider cannot leak into
  the suite. Real provider calls happen only in manual `--provider`
  evals / cassette recording, never in unit/integration runs.
- **No real third-party APIs in tests:** Gmail is Mockoon
  (`infrastructure/mockoon/gmail.json`, :3001); provider HTTP is mocked
  at the boundary or replayed from cassettes.
- **Real Postgres for claims/RLS:** concurrency, fencing, RLS and
  privilege behaviour are proven against the real `ledgerops_app` role
  (migrated test DB, role activated per session), not mocks — per the
  evolution rule in [DATA_INTEGRITY_ARCHITECTURE.md](DATA_INTEGRITY_ARCHITECTURE.md) §10.
- **Store nothing generated from the code under test:** golden/schema
  fixtures are hand-authored; the extraction JSON Schema artifact is
  asserted equal to model output in `tests/unit/test_extraction_contracts.py`.
- **E2E against production build:** Playwright `webServer` starts the
  API, beat, worker (concurrency 2) and `pnpm build && pnpm start`
  (dev Fast Refresh drops cold-route navigations — config comment in
  `apps/web/playwright.config.ts`); worker=1, retries only in CI.
- A session-scoped migrated test database is shared by pytest fixtures
  even for unit runs (documented CI consequence above); tests that need
  isolation use rollback-wrapped connections or freshly seeded tenants.
