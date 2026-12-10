# IMPLEMENTATION_PLAN.md — LedgerOps

_Last updated: 2026-12-10. Repository bootstrap snapshot; reconcile task status against the working branch before resuming implementation._

## Goal

Build the LedgerOps MVP: a multi-tenant, auditable document-processing workflow for accounting firms, proven end to end on one vertical slice:

purchase invoice intake → extraction → deterministic validation → human approval → CSV/JSON export.

This plan covers M0–M6. Execute autonomously within a milestone, then stop at its gate for human review. Gate V is mandatory but does not terminate the approved scope; proceed through M5 and M6 after approval at the relevant gates.

## Approval decisions

| Area | Decision |
|---|---|
| Scope | M0–M6 |
| Execution | Autonomous within milestones; stop at gates |
| AI extraction | Fixture-driven stub + local Tesseract OCR initially; no paid API dependency |
| Authentication | Self-hosted JWT + argon2id |
| UI timing | Alongside each milestone |

## Status and source of truth

The planning-agent status report supplied before repository bootstrap stated:
- 48 tasks total; 4/10 M0 tasks completed.
- Completed commits: T-0.1 `5291e6e`, T-0.2 `71edb50`, T-0.3 `5e65a8d`, T-0.4 `db1dcbe`.
- Working branch reported: `feat/m0-foundation`.
- Local services reported healthy: PostgreSQL on 5434, Redis on 6381, RustFS on 9002 (console 9003).
- Migration head reported as 0002.

**Verification caveat:** this GitHub repository was observed empty at bootstrap time (no branches or commits). Those reported local commits and services have not been verified in this repository and are not represented as repository history here. Reconcile by pushing/importing the actual `feat/m0-foundation` branch before creating further implementation commits. Do not recreate or overwrite existing local work.

## Locked technical decisions

| Area | Decision |
|---|---|
| Repo shape | Monorepo: `apps/api`, `apps/worker`, `apps/web`, `backend/`, `contracts/`, `migrations/`, `tests/`, `infrastructure/`, `docs/` |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2.x, Alembic, Pydantic v2, pydantic-settings, structlog, Uvicorn |
| Python tooling | `uv`; Ruff format/lint; mypy strict |
| Frontend | Next.js App Router, TypeScript strict, Tailwind, TanStack Query, Zod, Biome |
| JS tooling | pnpm |
| Database | PostgreSQL 17; UUID PKs, JSONB, UTC timestamptz; Alembic |
| Tenant isolation | Migration-owner role + non-superuser runtime role; PostgreSQL RLS using transaction-scoped `app.tenant_id` plus service-layer scoping |
| Async work | Celery + Redis as planned baseline, transactional outbox, bounded retries, DLQ table, worker leases. Re-evaluate PostgreSQL-backed polling if avoiding Redis meaningfully reduces operating cost/complexity; make the choice explicit before queue implementation. |
| Files | Storage abstraction; local filesystem for unit/dev and S3-compatible RustFS for local integration; private objects and short-lived downloads |
| Auth | Self-hosted argon2id; 15-minute access tokens; rotating 7-day refresh sessions; httpOnly cookies for web and Bearer auth for API; tenant derived from authenticated membership |
| Money | Decimal end-to-end; NUMERIC(18,4); decimal strings in JSON; no floats |
| AI | `DocumentExtractor`/`OCRProvider` protocols; fixture-driven deterministic stub + Tesseract; paid vendor adapters deferred |
| Observability | structlog JSON logs, request/correlation IDs, OpenTelemetry, health/readiness |
| CI | GitHub Actions: typecheck, lint, unit, integration (real PostgreSQL + RLS), security, E2E |

## Global gates

Run the repository's canonical gate script once scaffolded. Minimum checks:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy --strict backend apps/api apps/worker
uv run pytest -m "not integration and not e2e"
(cd apps/web && pnpm biome check . && pnpm tsc --noEmit)
```

Integration and E2E tests run when declared by the task and at the milestone integration checkpoint. No commit on red. Every task ends with tests, an atomic conventional commit, plan update and learning recorded in `AGENTS.md`.

## Parallel execution rules

1. **Single migration owner:** Alembic migration creation and ordering are serialized. Other workstreams propose schema changes; the migration owner integrates them.
2. **Contract freeze:** freeze shared API schemas, event payloads and generated types before parallel consumers implement against them.
3. **Ownership boundaries:** assign separate modules/directories and explicit file ownership to each workstream.
4. **Shared-file lock list:** do not concurrently edit root manifests, CI workflows, central settings, application entrypoints, Alembic environment/config, shared base models or generated contract artifacts.
5. **Isolated tests before merge:** each workstream passes its own unit/contract tests before integration.
6. **Integration checkpoints:** integrate and run cross-module tests before each milestone gate; no workstream bypasses gates.
7. **No security shortcuts:** RLS, RBAC, audit, approval, idempotency and tenant-scoping requirements remain mandatory.

## Dependency-aware milestone plan

The task IDs below are the approved 48-task plan. Parallel tracks are suggestions; dependency edges and shared-contract prerequisites are authoritative.

### M0 — Foundation (10 tasks)

| Task | Scope | Dependencies / parallel notes |
|---|---|---|
| T-0.1 | Repo scaffold + quality gates | First; serial |
| T-0.2 | Config, logging, error envelope, request IDs | T-0.1 |
| T-0.3 | DB core + migration 0001 | T-0.1; migration owner |
| T-0.4 | RLS + runtime app role | T-0.3; Gate A prerequisite |
| T-0.5 | Auth core | T-0.3; can develop alongside T-0.4 only against agreed DB/session contract |
| T-0.6 | RBAC policy module | T-0.5; permission matrix contract |
| T-0.7 | Audit event writer | T-0.3; coordinate schema migration |
| T-0.8 | Idempotency middleware | T-0.3; coordinate schema migration |
| T-0.9 | Tenants, memberships, clients API | T-0.4, T-0.6, T-0.7, T-0.8 |
| T-0.10 | Web shell + auth + clients UI | T-0.9; UI can scaffold independently after API contract freeze |

**Workstreams:** database/RLS (T-0.3–0.4); auth/RBAC (T-0.5–0.6); audit/idempotency (T-0.7–0.8); API/UI (T-0.9–0.10). Migration integration remains serialized.

**IC-0 / Gate A:** real runtime DB role; tenant A cannot read/write tenant B; missing tenant context fails closed; bootstrap path reviewed; auth refresh rotation/reuse tests pass; exhaustive RBAC matrix passes; audit atomicity and idempotency concurrency tests pass; basic client UI E2E passes.

### M1 — Document infrastructure (9 tasks)

| Task | Scope | Dependencies / parallel notes |
|---|---|---|
| T-1.1 | Storage abstraction | Can start after T-0.1; local FS + S3/RustFS |
| T-1.2 | Documents schema | T-0.3/T-0.4; migration owner |
| T-1.3 | Upload endpoint | T-1.1, T-1.2, T-0.7, T-0.8 |
| T-1.4 | Queue foundation | T-0.2; decide Redis/Celery vs DB polling explicitly |
| T-1.5 | Transactional outbox | T-1.4 |
| T-1.6 | Safe reprocess | T-1.3, T-1.4 |
| T-1.7 | Document inbox API | T-1.3 |
| T-1.8 | Document inbox + upload UI | T-1.7, T-0.10 |
| T-1.9 | Email intake (P1) | T-1.3; defer if it threatens vertical-slice critical path |

**Parallel tracks:** storage (T-1.1), DB schema (T-1.2), queue/outbox (T-1.4–1.5), API/upload (T-1.3, T-1.6–1.7), UI (T-1.8). Freeze document and event contracts before cross-track integration.

**IC-1 / Gate B:** upload → private storage → queue/outbox → audit works with idempotent retry; MIME/size/path guards pass; tenant-safe inbox/download; worker failure/retry behavior proven.

### M2 — AI processing (7 tasks)

| Task | Scope | Dependencies / parallel notes |
|---|---|---|
| T-2.1 | Extraction contracts | Can begin after T-0.1; freeze schema |
| T-2.2 | Document state machine | T-0.7 |
| T-2.3 | Provider protocols + stub adapter | T-2.1, T-2.2, T-1.5 |
| T-2.4 | OCR adapter + page evidence | T-2.3 |
| T-2.5 | Real AI adapter + version registry | Deferred under approved stub-only choice; do not add paid provider in this scope without new approval |
| T-2.6 | Evaluation harness (gold set) | Adapter contract and evaluation schema; can prepare fixtures in parallel; live-provider eval deferred |
| T-2.7 | Classification result handling | T-2.2, T-2.3 |

**Parallel tracks:** contracts/state machine (T-2.1–2.2); fixture adapter (T-2.3); OCR (T-2.4); eval fixture curation/harness (T-2.6); classification (T-2.7). T-2.5 remains a documented deferred task until a provider is explicitly selected.

**IC-2:** deterministic fixture extraction; Tesseract scanned-document OCR; page-linked evidence; malformed output fails safely; unknown/ambiguous document types route to review; no test depends on a live LLM.

### M3 — Deterministic validation, duplicates, exceptions (6 tasks)

| Task | Scope | Dependencies / parallel notes |
|---|---|---|
| T-3.1 | Rules engine core | T-2.1 |
| T-3.2 | Rules VAL-001…VAL-010 | T-3.1 |
| T-3.3 | Duplicate detection | T-3.2 |
| T-3.4 | Exception lifecycle | T-3.3, T-0.7 |
| T-3.5 | Exception + task API | T-3.4, T-0.6 |
| T-3.6 | Exceptions UI | T-3.5, T-1.8 |

**Parallel tracks:** rules core and fixtures; rule implementation; duplicate scoring after invoice-field contract; exception schema/state lifecycle under migration owner; UI after API contract freeze.

**IC-3 / Gate C:** deterministic, versioned validation; duplicate candidates never auto-delete/reject; exception creation idempotent; evidence and resolution notes preserved; tenant/RBAC tests pass.

### M4 — Human operations (8 tasks)

| Task | Scope | Dependencies / parallel notes |
|---|---|---|
| T-4.1 | Review bundle API | T-3.5, T-2.3 |
| T-4.2 | Correction flow | T-4.1, T-3.4 |
| T-4.3 | Approval | T-4.2, T-0.6 |
| T-4.4 | Export | T-4.3, T-1.1 |
| T-4.5 | Review workspace UI | T-4.4; Gate V |
| T-4.6 | Checklists | T-4.5 |
| T-4.7 | Follow-ups | T-4.6 |
| T-4.8 | Checklist + follow-up UI | T-4.7 |

**Parallel tracks:** review UI components can be prototyped against frozen contracts while API is implemented; correction/approval/export sequencing remains strict. Checklists and follow-ups follow the vertical-slice gate unless independent prep is possible.

**IC-4 / Gate V:** complete E2E purchase invoice path: intake → extraction → validation → reviewer correction/review → authorized approval → immutable CSV/JSON export snapshot → audit trail. No unapproved export, stale approval, tenant leak or duplicate export.

### M5 — Reporting (4 tasks)

| Task | Scope | Dependencies / parallel notes |
|---|---|---|
| T-5.1 | Dashboard summary API | T-4.5 |
| T-5.2 | Metric snapshots + ROI | T-5.1 |
| T-5.3 | Audit search API | T-0.7; can proceed in parallel with T-5.1 |
| T-5.4 | Dashboard + reporting UI | T-5.2, T-5.3 |

**Parallel tracks:** dashboard aggregates (T-5.1), audit search (T-5.3), ROI definitions and pure-function tests (prepare alongside T-5.1); integrate UI (T-5.4) after contracts stabilize.

**IC-5 / Gate M5:** dashboard counts reconcile to fixtures; aggregates tenant-scoped and indexed; ROI distinguishes hours released from cash savings; audit search permission and pagination tests pass.

### M6 — Pilot readiness (6 tasks)

| Task | Scope | Dependencies / parallel notes |
|---|---|---|
| T-6.1 | Security test suite | T-4.5; security cases can be designed earlier |
| T-6.2 | Chaos / failure-path suite | T-4.4; scenarios/fixtures can be prepared earlier |
| T-6.3 | Observability + ops | T-5.1 |
| T-6.4 | CI/CD + deploy templates | T-6.1, T-6.2; pipeline skeleton can be prepared earlier |
| T-6.5 | Backup/restore + runbook | T-6.4; runbook draft can be prepared earlier |
| T-6.6 | Docs pack + ADRs | Keep docs current throughout; final parity review after T-6.5 |

**Parallel tracks:** security tests (T-6.1), chaos tests (T-6.2), observability (T-6.3), deployment templates/CI (T-6.4), docs/runbooks (T-6.5–6.6). Integrate after prerequisites and avoid overlapping shared CI/config files.

**IC-6 / Gate D:** security and chaos suites green; zero cross-tenant access; restore drill verified; CI gates block bad changes; observability spans API→worker; runbooks tested; docs match shipped behavior.

## Critical path

`T-0.1 → T-0.3 → T-0.4 → T-0.9 → T-0.10 → T-1.2/T-1.3 → T-1.4/T-1.5 → T-2.1/T-2.2/T-2.3 → T-3.1/T-3.2/T-3.3/T-3.4/T-3.5 → T-4.1/T-4.2/T-4.3/T-4.4/T-4.5`.

M5 and M6 follow Gate V, with independent preparation allowed earlier. The security gates are not parallelizable away.

## Explicitly deferred

Multi-agent orchestration, autonomous bookkeeping, GST filing, payment processing, bank reconciliation, general workflow builder, WhatsApp, custom OCR model, and accounting-system sync (CSV/JSON only until a pilot customer selects an integration). Paid extraction provider is not part of the initially approved implementation.

## Security and engineering invariants

- RLS is enforced by PostgreSQL with a non-superuser runtime role; tenant context is transaction-scoped and fail-closed.
- Tenant ID comes from authenticated membership, never request payload.
- Bootstrap INSERT exception is narrowly scoped, documented, tested, and reviewed at Gate A; arbitrary self-service privileged tenant/membership creation is prohibited.
- Refresh tokens are stored hashed at rest; rotation, reuse detection, revocation and concurrent refresh behavior are tested.
- Audit writes are append-only and atomic with business mutations.
- Idempotency is tenant/operation scoped and concurrency-safe.
- Money uses Decimal only; no floats.
- Document content is untrusted; no tool execution or URL fetching from extracted content.
- Approval and export require explicit authorization and immutable snapshots.
- Secrets, customer documents and production data are never committed.

## Known operational notes

- RustFS replaces MinIO for local S3-compatible development following the reported MinIO image pull failure. Keep storage logic vendor-neutral.
- Celery/Redis was in the initial plan; evaluate DB-backed polling against cost and operational simplicity before implementation, and document the selected approach.
- Do not silently claim local services, tests, or reported commits are present in this GitHub repository until their branch/history is pushed and verified.

## Definition of Done

A task is complete only when its acceptance criteria pass, relevant tests pass, quality gates are green, changes are committed atomically with a conventional commit, this plan is updated, and implementation learnings are recorded in `AGENTS.md`. Do not commit on red.
