# IMPLEMENTATION_PLAN.md — LedgerOps

_Last updated: 2026-12-14 by implementation agent (commercial phase opened; MVP scope and pilot definition frozen)_

## Goal

Build the LedgerOps MVP: a multi-tenant, auditable document-processing
workflow for accounting firms, proven end to end on one vertical slice
(purchase invoice intake → extraction → validation → human approval →
export) before widening scope.

Source of truth for requirements: `LedgerOps_Product_Engineering_Specification.md`.
No external task tracker is configured, so this file is the task source of truth.
One task per Ralph iteration. No commit on red.

## Status

- Total tasks: 49
- Completed: 49 (all numbered tasks)
- Remaining: 0 numbered tasks — open evidence workstream: representative gold corpus (blocked on real source documents; not a numbered task)
- Current milestone: **Gate D2 engineering complete — founder re-review (final remediation)**. Gate D1 APPROVED at `9ddba5a`; D1 follow-ups landed (snapshot REPEATABLE READ `5e740ea`, backup drill hardening, docs pack `e168d9e`); GitHub Actions green on PR head `227cec8` (run `49072187455`, incl. Backup drill (compose) job); current head re-verified via PR checks. **Platform development FROZEN at `227cec8` by founder decision (2026-12-13)** — next milestone is the real-corpus evaluation report, not further platform work. LiteParse OCR spike accepted as opt-in (default remains Tesseract; backend provenance migration `0030`). All 49 numbered tasks complete; sole remaining evidence workstream: representative gold corpus (blocked on real source documents — do not fabricate). Pilot-workflow scope only; not production certification. Data-integrity standard: `docs/DATA_INTEGRITY_ARCHITECTURE.md`
- **Approval status: APPROVED (REVISED) 2026-12-10** (A-A-A-A-A + parallel amendment)
- **Scope: all 49 tasks, M0 → M6.** Gate V remains mandatory, then M5/M6 continue.
- Execution: autonomous inside a milestone; **stop at every gate** (A/B/C/V/E/D1/D2).
- Parallelism: only across independent workstreams after contracts are frozen.

### Approval decisions (locked)

1. **A (revised)** — Build all 48 tasks, M0–M6. Do not stop permanently at Gate V; Gate V stays a mandatory acceptance milestone.
2. **A** — Autonomous inside a milestone; stop and report at every gate.
3. **A** — Stub extractor + Tesseract only. No paid AI API before Gate V (and none required after).
4. **A** — Self-hosted JWT + argon2id.
5. **A** — UI built alongside each milestone.

Amendment: parallelize independent workstreams, serialize migrations and
shared-file edits, and run integration checkpoints before every gate.

Constraint: OSS-first, free-tier friendly, locally runnable. No paid AI
provider, no mandatory paid infrastructure.

### Live todo

- [x] T-0.1 Repo scaffold + quality gates — `5291e6e`
- [x] T-0.2 Config, logging, error envelope, request IDs — `71edb50`
- [x] T-0.3 DB core + M0 migration — `5e65a8d`
- [x] T-0.4 RLS + app role — `db1dcbe`
- [x] Gate A security checklist (see above) — evidence complete, sign-off pending review
- [x] T-0.5 Auth core — `78c9339`
- [x] T-0.6 RBAC policy module — `b8fb1e4`
- [x] T-0.7 Audit event writer — `4399bb0`
- [x] T-0.8 Idempotency service — `ecf17d0`
- [x] T-0.9 Clients/memberships API — `831ff91`
- [x] T-0.10 Web shell + auth + clients UI — `4288dc8`
- [x] T-0.11 Foundation observability — `bbc80a7`
- [x] **Gate A** — IC-0: **APPROVED 2026-12-10** (evidence at `f350fab`; PR #1 remains draft/unmerged)
- [x] T-1.1 Storage abstraction — `272b7a4`
- [x] T-1.2 Documents schema (migration 0009) — `d92a0eb`
- [x] T-1.4 Queue foundation + DLQ (migration 0010) — `5b275cc`
- [x] T-1.5 Transactional outbox (migration 0011) — `15671d7`
- [x] T-1.3 Secure upload (intake pipeline) — `b579782`
- [x] T-1.6 Safe reprocessing (migration 0012) — `e14d44c`
- [x] T-1.7 Document inbox API — `8687edf`
- [x] T-1.8 Inbox + upload UI — `0a202e3`
- [x] T-1.9 Integration contract + Mockoon evidence (migration 0013) — `d5140d9`
- [x] **Gate B** — APPROVED by founder 2026-12-11 (M1 accepted at `e22edc9` + remediation `fb266b7`; PR #1 remains draft/unmerged)
- [x] T-2.1 Extraction contracts — `b369fcd`
- [x] T-2.2 Document state machine — `4d64cc6`
- [x] T-2.3 Provider protocols + stub pipeline (migration 0016) — `cbdbaf6`
- [x] T-2.4 OCR adapter — `844311f`
- [x] T-2.7 Classification handling (migration 0017) — `26edc0f`
- [x] T-2.6 Evaluation harness (gold set) — `db281bb`
- [x] T-2.5 Real AI adapter (Gate V) — OpenRouter opt-in, stub default; fencing/timeout lifecycle remediated — `6a62d81`
- [x] M2 founder checkpoint sign-off — **APPROVED by founder 2026-12-11 at `0dd9c6c`**
- [x] IC-2 (M3 acceptance) — **APPROVED by founder 2026-12-11 at `6074c65`** (deterministic rules, duplicate candidates, exception idempotency verified; PR #1 remains draft/unmerged)
- [x] M3 (T-3.1…T-3.6) → IC-2 APPROVED at `6074c65` (Gate C follows M4)
- [x] M4 vertical slice (T-4.1–T-4.5) — APPROVED at `7c679b4`
- [x] T-4.6 Checklists (migration 0026) — `8877f02`
- [x] T-4.7 Follow-ups (migration 0027) — `46d5d57`
- [x] T-4.8 Checklist + follow-up UI — `f13a030`
- [x] T-5.1 Dashboard summary API — `d98b0e8`
- [x] T-5.3 Audit search API — `debe191`
- [x] T-5.2 ROI + metric snapshots (migration 0028) — `e03aebe`
- [x] T-6.1 Security suite (12/12 §12.4; found+fixed revoked-session bug) — `a591c0f`
- [x] T-6.2 Chaos suite (§12.3 invariants) — `3c3fe1c`
- [x] T-5.4 Reporting UI — `db8128b`
- [x] T-6.3 Observability + kill switch — `a51aaa1`
- [x] T-6.4 CI/CD templates — `0ece0e9`
- [x] Data Integrity Architecture standard — `docs/DATA_INTEGRITY_ARCHITECTURE.md`
- [x] **Gate D1** — **APPROVED by founder at `9ddba5a`** (2026-12-12; M4+M5 complete, qualifications: RR snapshots, CI execution, T-6.5, gold corpus — all addressed except gold corpus)
- [x] T-6.5 Backup/restore drill + runbook — `67f4803`
- [x] Snapshot REPEATABLE READ consistency (D1 follow-up) — `5e740ea`
- [x] GitHub Actions CI green on PR head (`67f4803`: typecheck/lint/unit/web-unit/integration+security/e2e pass; deploy skipped by design)
- [x] T-6.6 Documentation pack + ADRs (`docs/ARCHITECTURE.md` … `docs/DECISIONS.md`, 13 docs)
- [x] **Gate V** — **APPROVED by founder at `6a62d81`** (2026-12-11; adapter, claim fencing, timeout/cancellation lifecycle accepted; ledger = best-effort telemetry, gold-v1 = synthetic plumbing only; PR #1 remains draft/unmerged, approval is not merge authorization)
- [x] M5 (T-5.1…T-5.4) → **Gate D1 APPROVED** (founder, at `9ddba5a`)
- [x] M6 (T-6.1…T-6.6) → **Gate D2** engineering complete — founder sign-off pending final remediation (this commit); pilot workflow only, not production certification

## Locked technical decisions

| Area | Decision |
|---|---|
| Repo shape | Monorepo exactly per spec §5.2 (apps/api, apps/worker, apps/web, backend/, contracts/, migrations/, tests/, infrastructure/, docs/) |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2.x, Alembic, Pydantic v2, pydantic-settings, structlog, uvicorn |
| Python tooling | `uv` only (no pip/poetry). Ruff + format, `mypy --strict` |
| Frontend | Next.js App Router, TypeScript strict, Tailwind, TanStack Query, `zod`, Biome + `tsc --noEmit` |
| JS tooling | `pnpm` only (no npm/yarn) |
| Database | PostgreSQL 17 (container), UUID PKs, JSONB, UTC timestamptz, Alembic migrations |
| Tenant isolation | Two DB roles: migration owner + non-superuser `ledgerops_app`. RLS with transaction-scoped `app.tenant_id`, plus service-layer scoping |
| Async work | Celery + Redis (spec §6.5), transactional outbox, bounded retries (3), DLQ table, worker leases |
| Files | Storage abstraction: local FS (dev/unit) + S3-compatible RustFS (integration/prod). Private only, short-lived presigned downloads |
| Auth | Self-hosted: argon2id passwords, JWT access (15 min) + rotating refresh (7 d), httpOnly cookies for web, Bearer for API. Tenant from membership, never from request body |
| Money | `Decimal` end to end; `NUMERIC(18,4)` in DB; decimal strings in JSON. No floats |
| AI | `DocumentExtractor` / `OCRProvider` protocols. Fixture-driven stub adapter for all tests + Tesseract local OCR. **No paid provider in this run.** |
| Observability | structlog JSON logs, request/correlation IDs, OpenTelemetry traces, health/readiness endpoints |
| CI | GitHub Actions: typecheck, lint, unit, integration (real Postgres + RLS), security, e2e |

### Local ports (avoid host conflicts)

`5432`/`6379`/`5433`/`6380` are already used by other local projects, so:

| Service | Host port |
|---|---|
| Postgres 17 | `5434` |
| Redis 7 | `6381` |
| RustFS S3 API | `9002` |
| RustFS console | `9003` |

Pinned versions observed 2026-12-10: Next.js `16.5.1`, Tailwind `4.3.5`,
Biome `2.6.10`. Python deps resolved by `uv` at scaffold time and locked
in `uv.lock`.

## Parallel execution strategy

Work is split into workstreams with disjoint file ownership. A workstream
may start only when its **prerequisites are merged**, its **contracts are
frozen**, and it owns the files it touches.

### M0 — Foundation

| WS | Tasks | Files owned | Prereq |
|---|---|---|---|
| 0A DB & migrations | T-0.3, T-0.4 | `migrations/**`, `backend/infrastructure/database/**` | T-0.1 |
| 0B API core | T-0.2, T-0.8 | `apps/api/**` (non-route), `backend/infrastructure/idempotency/**` | T-0.1 |
| 0C Auth & RBAC | T-0.5, T-0.6, T-0.7 | `backend/application/policies/**`, `backend/domain/audit/**`, `apps/api/auth/**` | T-0.3 |
| 0D Clients API | T-0.9 | `apps/api/routes/clients*`, `backend/domain/clients/**` | 0A, 0C |
| 0E Web shell | T-0.10 | `apps/web/**` | T-0.9 (contracts) |

Rule: **0A is the only migration owner in M0.** 0B and 0C may write code
but must not add Alembic revisions until 0A hands off. 0E starts against
the published OpenAPI contract, not a guessed shape.

### M1 — Document infrastructure

| WS | Tasks | Files owned | Prereq |
|---|---|---|---|
| 1A Storage | T-1.1 | `backend/infrastructure/storage/**` | T-0.1 |
| 1B Queue + outbox | T-1.4, T-1.5 | `apps/worker/**`, `backend/infrastructure/queue/**` | T-0.2 |
| 1C Documents schema | T-1.2 | migration batch 2 only | Gate A |
| 1D Upload | T-1.3 | `apps/api/routes/documents.py`, `backend/domain/documents/**` | 1A, 1C, T-0.7, T-0.8 |
| 1E Reprocess + inbox | T-1.6, T-1.7 | `backend/application/use_cases/documents/**` | 1D, 1B |
| 1F Inbox UI | T-1.8 | `apps/web/**` | 1E, T-0.10 |
| 1G Email intake (P1) | T-1.9 | `backend/infrastructure/email/**` | 1D |

Rule: 1A, 1B, 1C can run concurrently (no shared files). Migration batch
2 is authored by **one owner** after Gate A. 1D waits for all three.

### M2 — AI processing

| WS | Tasks | Files owned | Prereq |
|---|---|---|---|
| 2A Extraction contracts | T-2.1 | `contracts/extraction/**` | T-0.1 |
| 2B State machine | T-2.2 | `backend/domain/workflows/**` | T-0.7 |
| 2C Stub adapter + tasks | T-2.3 | `backend/infrastructure/ai/**` | 2A, 2B, T-1.5 |
| 2D OCR | T-2.4 | `backend/infrastructure/ai/ocr/**` | 2C |
| 2E Evaluation dataset | T-2.6 | `evals/**`, `tests/fixtures/gold/**` | 2A |
| 2F Classification handling | T-2.7 | `backend/domain/documents/classification*` | 2B, 2C |

Rule: **extraction schema (2A) freezes first**; 2C and 2E may then run in
parallel because they share only the frozen schema artifact. 2D waits for
the OCR protocol from 2C.

### M3 — Validation and exceptions

| WS | Tasks | Files owned | Prereq |
|---|---|---|---|
| 3A Rules engine | T-3.1 | `backend/validation/engine.py`, `registry.py` | 2A |
| 3B Rule implementations | T-3.2 | `backend/validation/rules/**` | 3A |
| 3C Duplicate detection | T-3.3 | `backend/validation/duplicates/**` | 3A |
| 3D Exception lifecycle | T-3.4 | migration batch 3, `backend/domain/exceptions/**` | 3B, T-0.7 |
| 3E Exception + task API | T-3.5 | `apps/api/routes/{exceptions,tasks}.py` | 3D, T-0.6 |
| 3F Exceptions UI | T-3.6 | `apps/web/**` | 3E, T-1.8 |

Rule: 3B and 3C run in parallel (separate rule modules). 3D owns the only
migration in M3. 3E may scaffold routes from OpenAPI before 3D lands, but
merges after.

### M4 — Human operations

| WS | Tasks | Files owned | Prereq |
|---|---|---|---|
| 4A Review bundle | T-4.1 | `apps/api/routes/review.py` | 3E, 2C |
| 4B Correction | T-4.2 | `backend/application/use_cases/corrections/**` | 4A, 3D |
| 4C Approval | T-4.3 | migration batch 4, `backend/domain/approvals/**` | 4B, T-0.6 |
| 4D Export | T-4.4 | `backend/application/use_cases/exports/**` | 4C, 1A |
| 4E Review UI | T-4.5 | `apps/web/**` | 4D |
| 4F Checklists (FR-013) | T-4.6 | migration batch 5, `backend/domain/checklists/**` | 4E |
| 4G Follow-ups (P1) | T-4.7 | `backend/domain/followups/**` | 4F |
| 4H Checklist UI | T-4.8 | `apps/web/**` | 4G |

Rule: 4A→4D is the approval chain and is **strictly serial**. 4F may start
contracts-only once Gate V passes; it must not share a migration with 4C.
Approvals and exports are never parallelized against each other.

### M5 — Reporting (4 parallel tracks)

| WS | Tasks | Files owned | Prereq |
|---|---|---|---|
| 5A Dashboard API | T-5.1 | `apps/api/routes/dashboard.py` | Gate V |
| 5B Audit search | T-5.3 | `apps/api/routes/audit.py` | T-0.7 |
| 5C Metrics + ROI | T-5.2 | `backend/application/metrics/**` | 5A |
| 5D Reporting UI | T-5.4 | `apps/web/**` | 5A, 5B, 5C |

Rule: 5A, 5B, 5C share **no files** and run concurrently. 5C consumes the
dashboard response contract, not its implementation. 5D is the only
integration point.

### M6 — Pilot readiness (parallel)

| WS | Tasks | Files owned | Prereq |
|---|---|---|---|
| 6A Security suite | T-6.1 | `tests/security/**` | Gate V |
| 6B Chaos suite | T-6.2 | `tests/integration/chaos/**` | T-4.4 |
| 6C Observability | T-6.3 | `backend/infrastructure/observability/**` | 5A |
| 6D CI/CD | T-6.4 | `.github/**`, `infrastructure/**` | T-6.1, T-6.2 |
| 6E Backup + runbook | T-6.5 | `scripts/backup/**`, `docs/RUNBOOK.md` | 6D |
| 6F Docs + ADRs | T-6.6 | `docs/**` | 6E |

Rule: 6A, 6B, 6C, and **doc drafting** run in parallel. 6D merges them into
one pipeline. 6F is prepared progressively from M0 and finalized last.

### Critical path

`T-0.1 → T-0.3 → T-0.4 → T-0.5/0.6 → T-0.9 → T-0.10`
`→ T-1.2 → T-1.3 → T-1.4/1.5 → T-1.7 → T-1.8`
`→ T-2.1 → T-2.2 → T-2.3 → T-3.1 → T-3.2 → T-3.3 → T-3.4 → T-3.5`
`→ T-4.1 → T-4.2 → T-4.3 → T-4.4 → T-4.5`
`→ T-5.1 → T-5.4 → T-6.1/6.2 → T-6.4 → T-6.5 → T-6.6`

Any task not on this path may slip without moving a gate.


### Gate A security review checklist (blocking, added 2026-12-10)

**Bootstrap privilege**
- [x] `ledgerops_app` has **no** INSERT on `tenants` or `users`; the broad
      `WITH CHECK (true)` policies are removed.
- [x] Firm onboarding runs only through the owner-role provisioner CLI, never a public endpoint.
- [x] Invites use one narrow `SECURITY DEFINER` function, not broad INSERT rights.
- [x] Tenant + initial OWNER membership are created in a single transaction.
- [x] No public registration endpoint exists.
- [x] The provisioner path is audited and refuses to run twice for the same slug.

**Application role**
- [x] `ledgerops_app` cannot bypass RLS, alter policies, change ownership, read
      `alembic_version`, or disable audit triggers.
- [x] Grants cover only runtime operations (verified by a privilege test).
- [x] Pooled connections cannot leak `app.tenant_id` / `app.user_id` between requests.
- [x] Tenant switching re-resolves membership and permissions; revoked membership fails closed.

**Auth**
- [x] Refresh tokens are stored as hashes only; plaintext never touches the DB.
- [x] Rotation, reuse detection, revocation and logout are tested.
- [x] Concurrent refresh: exactly one succeeds; the loser does not revoke a healthy session.
- [x] Access tokens are short-lived; no token value is exposed to browser JavaScript.

**Audit**
- [x] Actor, tenant, request id and correlation id are recorded.
- [x] Audit writes commit or roll back with the business mutation.

**Idempotency**
- [x] Keys are scoped by (tenant, key); concurrent duplicates are safe.

**Observability (Stage 1, T-0.11)**
- [x] Structured JSON logs carry request/correlation ids and trace/span ids; no secrets/tokens in logs.
- [x] OpenTelemetry spans created for API requests; trace context propagates API → Celery task headers.
- [x] `/metrics` exposes Prometheus series for HTTP rate/latency/errors with service/environment labels; DB pool gauges present.
- [x] `/health` (liveness) and `/ready` (DB+Redis) semantics tested, incl. dependency failure.
- [x] Worker task lifecycle (start/success/failure/retry) logged structured with task id.

### Integration checkpoints (before each gate)

| Checkpoint | Runs | Must prove |
|---|---|---|
| IC-0 | before Gate A | migrations up/down, RLS cross-tenant denial, RBAC matrix, audit immutability |
| IC-1 | before Gate B | upload→storage→queue→audit, crash-safe retry, no duplicate effects |
| IC-2 | before Gate C | deterministic rules, duplicate candidates never auto-resolved, exception idempotency |
| IC-3 | before Gate V | full §21 slice + §12.5 e2e, approval gating, export hash |
| IC-4 | before Gate E | checklists + follow-ups, readiness math |
| IC-5 | before Gate D1 | dashboard numbers reconcile, ROI formulas, audit search permissions |
| IC-6 | before Gate D2 | security 12/12, chaos invariants, backup restore drill, CI green |

### Parallel-work conflict rules (non-negotiable)

1. **One migration owner.** Only one workstream may create/modify an
   Alembic revision at a time. Revisions are numbered in a reserved batch;
   `down_revision` is set by that owner only.
2. **Contract-first.** OpenAPI schemas, extraction schema, event payloads
   and shared TypeScript/Pydantic types are frozen and committed before any
   dependent workstream starts. A change requires a decision-log entry.
3. **Module ownership.** No workstream edits a directory it does not own.
4. **Shared-file lock list** — never edited concurrently:
   `pyproject.toml`, `uv.lock`, `pnpm-lock.yaml`, root `package.json`,
   `pnpm-workspace.yaml`, `docker-compose.yml`, `.env.example`, `Makefile`,
   `apps/api/main.py`, `apps/web/package.json`, `apps/web/tsconfig.json`,
   Alembic `env.py`. Changes go through an explicit integration task.
5. **Isolated green tests first.** A workstream merges only when its own
   test subset passes locally; the integration checkpoint then runs the
   full gate set.
6. **Gates are never bypassed.** Parallelism is a scheduling choice, not a
   quality waiver. RLS, RBAC, approval and audit requirements are fixed.
7. **OSS-first.** No paid provider, hosted service or proprietary
   dependency may become required to pass CI or run locally.

### Preparation alongside implementation

These start early and are not postponed to M6:
- `docs/` drafts per milestone (updated in the same commit as the feature).
- Gold evaluation fixtures seeded from M2, expanded during M3.
- Security test design written during M1, implemented in T-6.1.
- Deploy/CI templates drafted in M0, completed in T-6.4.
- Runbook entries written when the failure mode is implemented.



```
uv run ruff format --check . && uv run ruff check .
uv run mypy --strict backend apps/api apps/worker
uv run pytest -m "not integration and not e2e"
(cd apps/web && pnpm biome check . && pnpm tsc --noEmit)
# integration/e2e only when declared by the task
```

Definition of Done = spec §17 checklist + gates green + atomic
conventional commit + this file updated + learning appended to AGENTS.md §13.

---

## M0 — Foundation (multi-tenant skeleton, auth, RBAC, clients)

### T-0.1 — Repo scaffold + quality gates — ✅ DONE (`5291e6e`)
- **Scope:** dir tree per §5.2; root `pyproject.toml` (uv), `pnpm-workspace.yaml`; `.env.example`; `docker-compose.yml` (postgres:17, redis:7, minio); Makefile/scripts for gates; `.gitignore`; `git init`; pre-commit (ruff/format/biome) + pre-push (full gates) hooks.
- **Accept:** `uv sync` and `pnpm install` succeed from clean clone; `make gates` passes on the empty skeleton; containers start healthy.
- **Phase:** UNIT · **Deps:** none
- **Result:** `make gates` green; postgres/redis/rustfs healthy on 5434/6381/9002; S3 roundtrip proven.

### T-0.2 — Config, logging, error envelope, request IDs — ✅ DONE (`71edb50`)
- **Scope:** pydantic-settings config; structlog JSON logging with secret redaction; global exception handlers returning `{"error": {code,message,request_id,details}}`; request-id + correlation-id middleware; `/health` `/ready`.
- **Accept:** unit tests for envelope shape, correlation propagation, redaction; no secrets in logs.
- **Phase:** UNIT · **Deps:** T-0.1
- **Result:** 12 unit tests; `/ready` proves DB+Redis; secrets redacted.

### T-0.3 — DB core + M0 migration — ✅ DONE (`5e65a8d`)
- **Scope:** async engine/session; declarative base with UUID PK, timestamptz mixins; Alembic init; migration 0001 for `tenants`, `users`, `memberships`, `clients`, `accounting_periods` incl. composite tenant-aware FKs and indexes.
- **Accept:** migration applies + downgrades cleanly on PG17; model↔schema parity test; UTC-only timestamps.
- **Phase:** INTEGRATION · **Deps:** T-0.1
- **Result:** `alembic check` drift-free; upgrade/downgrade roundtrip on an isolated DB.

### T-0.4 — RLS + app role — ✅ DONE (`db1dcbe`)
- **Scope:** migration 0002 creating `ledgerops_app` (NOLOGIN, no BYPASSRLS), grants, `ENABLE ROW LEVEL SECURITY` + policies reading `current_setting('app.tenant_id')`; session helper that sets it per transaction; CI bootstrap creates role passwords.
- **Accept:** connecting as the real app role, tenant A sees zero rows of tenant B for every M0 table; missing tenant context sees zero rows (fail closed).
- **Phase:** INTEGRATION · **Deps:** T-0.3
- **Result:** 7 security tests; no context = no rows; cross-tenant write rejected; app role cannot read `alembic_version`.

### T-0.5 — Auth core — ✅ DONE (`78c9339`)
- **Added:** hash refresh tokens at rest; rotation, reuse detection, revocation, logout; concurrent-refresh test; 15-minute access tokens; httpOnly cookies only (no token in any response body).
- **Scope:** argon2id hashing; JWT mint/verify with `iss`/`aud`; login, refresh (rotation + reuse detection), logout; `current_user` dependency; `tenant_context` dependency resolving active membership.
- **Accept:** unit tests for expiry, bad signature, refresh reuse; tenant id is never accepted from request payload.
- **Phase:** UNIT · **Deps:** T-0.3

### T-0.6 — RBAC policy module — ✅ DONE (`b8fb1e4`)
- **Added:** tenant switching re-resolves membership + role server-side; revoked membership fails closed; permissions never trusted from the token.
- **Scope:** permission enum + role→permission matrix from §13.1; `require_permission` dependency; deny-by-default; configurable manager-approval flag per tenant.
- **Accept:** exhaustive matrix test — every role × action asserted; bookkeeper cannot approve/export; client user limited to own client.
- **Phase:** UNIT · **Deps:** T-0.5

### T-0.7 — Audit event writer — ✅ DONE
- **Added:** record tenant_id, actor, action, request_id and correlation_id; append-only trigger blocks UPDATE/DELETE for the app role.
- **Scope:** `audit_events` migration (append-only), writer service accepting actor/action/before/after/correlation, DB trigger blocking UPDATE/DELETE for app role.
- **Accept:** audit row written inside the same transaction as the state change (rollback removes both); app role cannot mutate audit rows.
- **Phase:** INTEGRATION · **Deps:** T-0.3

### T-0.8 — Idempotency middleware — ✅ DONE
- **Added:** keys scoped by (tenant, key) with unique constraint; concurrent duplicate requests serialized and tested.
- **Scope:** `idempotency_records` table + dependency for mutating endpoints: request hash, response replay, 409 on key reuse with different body.
- **Accept:** duplicate POST returns the original response and creates one row; changed body with same key → 409.
- **Phase:** INTEGRATION · **Deps:** T-0.3

### T-0.9 — Clients, memberships API — ✅ DONE (`831ff91`)
- **Added:** every endpoint tested against the real `ledgerops_app` role; invites via narrow SECURITY DEFINER; owner-role provisioner CLI for firms; atomic tenant + OWNER membership.
- **Scope:** schemas + routes for clients CRUD, periods, user invite/list, membership role change; pagination envelope; audit on each mutation.
- **Accept:** contract tests for all endpoints; cross-tenant reads 404 (not 403 leak); invite duplicate email handled.
- **Phase:** CONTRACT · **Deps:** T-0.4,T-0.6,T-0.7,T-0.8

### T-0.10 — Web shell + auth + clients UI — ✅ DONE
- **Added:** access/refresh tokens live only in httpOnly cookies; no localStorage/sessionStorage; CORS locked to the web origin with credentials.
- **Scope:** Next app, layout/nav per §11.2, login page, typed API client, auth guard, clients list/create/detail.
- **Accept:** Playwright smoke: login → create client → see it listed; `tsc`/Biome clean.
- **Phase:** E2E · **Deps:** T-0.9
- **Result:** typed client from generated OpenAPI types, single-flight refresh with one retry, server-side client search (`q`), tenant preserved across refresh (migration 0008); 22 web unit tests; Playwright 6/6 on a production server (dev-mode Fast Refresh drops cold-route navigations, so E2E runs `pnpm build && pnpm start`).

### T-0.11 — Foundation observability (Stage 1) — ✅ DONE
- **Added (2026-12-10, observability audit):** brought forward from T-6.3 — foundational instrumentation must exist before documents flow, not in M6. Stage 2 (dashboards, alerting, queue lag/DLQ, per-document cost, runbooks, kill switch) stays in T-6.3.
- **Scope:** OpenTelemetry SDK + FastAPI instrumentation (vendor-neutral, OTLP endpoint via env, off by default); trace context propagation through Celery task headers + worker task lifecycle structured logs; Prometheus `/metrics` (HTTP rate/latency/errors, service/environment labels, DB pool gauges); trace_id/span_id in structlog output; sensitive-data redaction tests.
- **Accept:** automated tests prove spans are created for API requests, traceparent propagates API→Celery task, `/metrics` exposes labelled series, logs carry trace IDs without secrets; existing `/health`/`/ready` behaviour unchanged.
- **Phase:** INTEGRATION · **Deps:** T-0.2, T-0.10

---

## M1 — Document infrastructure (intake, storage, queue, outbox)

### T-1.1 — Storage abstraction — ✅ DONE
- **Scope:** `StorageBackend` protocol; local FS + S3/RustFS impls; content-addressed keys; streaming upload; presigned GET (60 s); path-traversal + key-leak guards.
- **Accept:** round-trip put/get/delete on both backends; no public bucket; signed URL expires.
- **Phase:** INTEGRATION · **Deps:** T-0.1

### T-1.2 — Documents schema — ✅ DONE
- **Scope:** migration 0003: `document_versions`, `documents` with composite FKs, status enum, sha256, size check, tenant-aware indexes.
- **Accept:** migration up/down; a document cannot reference another tenant's client (FK rejects).
- **Phase:** INTEGRATION · **Deps:** T-0.3,T-0.4

### T-1.3 — Upload endpoint — ✅ DONE
- **Scope:** multipart upload; extension allow-list + magic-byte MIME sniff; size cap; streaming SHA-256; malware-scan hook (interface + no-op impl); atomic create document+version+audit; idempotency.
- **Accept:** spec §12.2 intake cases pass (valid, bad ext, MIME mismatch, empty, oversize); storage written only after DB commit or compensating delete on failure.
- **Phase:** INTEGRATION · **Deps:** T-1.1,T-1.2,T-0.7,T-0.8

### T-1.4 — Queue foundation — ✅ DONE
- **Scope:** Celery app, Redis broker, task base class with correlation propagation, retries 3 + exp backoff, time limits, acks_late, prefetch 1, DLQ table + failed-task handler, worker healthcheck.
- **Accept:** a poisoned task lands in DLQ after 3 attempts, not lost; retries carry the same correlation id.
- **Phase:** INTEGRATION · **Deps:** T-0.2

### T-1.5 — Transactional outbox — ✅ DONE
- **Scope:** `outbox_events` table; writer inside domain transactions; relay task with `FOR UPDATE SKIP LOCKED`; idempotent consumer keyed by event id.
- **Accept:** consumer processed twice → one effect; publisher crash → event still delivered after restart.
- **Phase:** INTEGRATION · **Deps:** T-1.4

### T-1.6 — Safe reprocess — ✅ DONE
- **Scope:** `POST /documents/{id}/reprocess`: authorizes, supersedes prior run, resets status via state machine, enqueues one job, no duplicate open exceptions.
- **Accept:** 5 concurrent reprocess calls → one active job; failed→RECEIVED transition only for FAILED.
- **Phase:** INTEGRATION · **Deps:** T-1.3,T-1.4

### T-1.7 — Document inbox API — ✅ DONE
- **Scope:** list with filters (client, status, type, date, assignee), cursor pagination, detail bundle (document+versions+latest run), versions endpoint, authorized download.
- **Accept:** filters/pagination contract tests; cross-tenant list returns empty; download requires permission and is short-lived.
- **Phase:** CONTRACT · **Deps:** T-1.3

### T-1.8 — Document inbox + upload UI — ✅ DONE
- **Scope:** inbox table, upload dialog, status chips, detail skeleton.
- **Accept:** Playwright: upload PDF → row appears with RECEIVED; validation error rendered inline.
- **Phase:** E2E · **Deps:** T-1.7,T-0.10

### T-1.9 — Integration contract + Mockoon evidence (P1) — ✅ DONE
- **Approved scope (2026-12-10, founder):** 1A provider-neutral contract + Mockoon fixtures + failure tests (real Gmail/M365 adapters deferred post-Gate B); 2A tenant-owned mailbox connection record is the tenant authority — never trust tenant_slug/tenant ids from webhook payloads — plus per-connection webhook-secret authentication validated against the connection record; 3A Gmail-only Mockoon env for Gate B (watch/history/messages/attachments + Pub/Sub-style notifications, duplicate/invalid/429/500/missed scenarios); 4A IMAP retained as disabled-by-default fallback adapter, NO 60s beat, no polling-primary behaviour. See `docs/M1_AUTONOMOUS_MANDATE.md`.
- **Scope:** `integration_connections` + `integration_events` receipts (migration 0013); Gmail adapter (sync HTTP client) behind the provider port; notification-only webhook (persist + dedupe + outbox, ack 202); worker consumer fetching via adapter into the shared upload pipeline; history reconciliation + watch renewal tasks; Mockoon env (`infrastructure/mockoon/gmail.json`, compose `mock-gmail` on :3001).
- **Accept (Gate B):** duplicate notification → one document; invalid webhook auth → 401; provider 429 → bounded retry; provider 500 × retries → DLQ; missed notification recovered by reconciliation; tenant isolation across connections/events/documents; IMAP inactive unless configured; Mockoon tests need no live Gmail credentials.
- **Phase:** INTEGRATION · **Deps:** T-1.3, T-1.4, T-1.5
- **Result:** connection-authority webhook (per-connection secret), durable deduplicated receipts, worker fetch via Gmail adapter into the shared pipeline, history reconciliation + watch renewal, IMAP manual fallback only. **Gate B remediation (migrations 0014+0015):** `integration_message_claims` gives (connection, provider_message_id) a single DB-enforced owner with per-execution claim tokens + monotonic generation fencing (conditional heartbeat/finish; stale workers rejected, incl. same-receipt simultaneous executions), 60s heartbeat TTL takeover run by a dedicated heartbeat thread (SQL-side expiry, status-guarded CAS so COMPLETED claims cannot resurrect), attachment-level identity rows (`integration_attachment_ingestions`) linking each provider attachment to its document transactionally, and a stable per-attachment idempotency key as the upload backstop so a superseded worker cannot commit a duplicate document — concurrent duplicates, takeover-during-ingest, crash-after-upload, and stale-completion scenarios proven by real-Postgres concurrency tests (208 pytest). **GitGuardian triage (2026-12-11):** every flagged value in `.env.example`/`docker-compose.yml` history is the same documented local-dev default family (`ledgerops_local_dev`, `local-dev-only-not-a-real-secret`); no real credential was committed or reused; files annotated local-only and production startup rejects the default JWT secret. Gate B APPROVED by founder 2026-12-11.

---

### Gate B checklist (IC-1) — evidence at review time

- [x] Upload → storage → DB → outbox → relay → queue → worker → status → audit demonstrated end-to-end
- [x] Tenant isolation across documents, events, connections (RLS + composite FKs)
- [x] Retries bounded (3 + backoff); DLQ captures exhausted tasks with correlation ids
- [x] Duplicate upload/notification/reprocess create no duplicate documents or active runs
- [x] Reprocessing: FAILED-only reset, prior runs superseded (history retained)
- [x] Correlation/trace propagation API → outbox → Celery → worker; lifecycle logs structured
- [x] T-1.9 Mockoon scenarios: duplicate, invalid auth, 429 retry, 500→DLQ, missed→reconciled
- [x] Full gates green: scripts/gates.sh, pytest, web unit, Playwright E2E, alembic check


## M2 — AI processing (classification, extraction, evidence)

### T-2.1 — Extraction contracts — ✅ DONE
- **Scope:** Pydantic models from §4.2 (Decimal money, `extra="forbid"`), `FieldEvidence`, per-field wrapper; generated JSON Schema committed under `contracts/extraction/`.
- **Accept:** schema artifact equals model output in a test; unknown keys rejected; floats rejected.
- **Phase:** UNIT · **Deps:** T-0.1

### T-2.2 — Document state machine — ✅ DONE
- **Scope:** explicit transition table from §6.1, guard conditions (approval only by authorized reviewer, export only when APPROVED), service that writes state + audit atomically.
- **Accept:** every legal edge allowed, every illegal edge rejected with stable error code; no direct status writes outside the service.
- **Phase:** UNIT · **Deps:** T-0.7

### T-2.3 — Provider protocols + stub adapter — ✅ DONE
- **Scope:** `DocumentExtractor`/`OCRProvider`; fixture-driven stub keyed by sha256; classify + extract tasks persisting `extractions` with evidence, confidence, provider/model/prompt/schema versions.
- **Accept:** deterministic stub output; malformed provider JSON → extraction rejected, document FAILED, no partial rows.
- **Phase:** INTEGRATION · **Deps:** T-2.1,T-2.2,T-1.5

### T-2.4 — OCR adapter + page evidence — ✅ DONE
- **Scope:** tesseract-based local OCR for PDF/image; page count, language, per-page text/blocks; multi-page evidence mapping.
- **Accept:** multi-page fixture preserves page numbers on every field; scanned image produces text.
- **Phase:** INTEGRATION · **Deps:** T-2.3

### T-2.5 — Real AI adapter + version registry — ✅ DONE (Gate V; stub remains default)
- **Scope:** chosen vendor adapter (vision), structured-output enforcement, timeout/circuit breaker, cost+latency capture, model/prompt registry rows.
- **Accept:** contract test against a recorded cassette; provider timeout degrades to retry then explicit FAILED; no key in logs.
- **Phase:** CONTRACT · **Deps:** T-2.3

### T-2.6 — Evaluation harness (gold set) — ✅ DONE
- **Scope:** `evals/` dataset loader, per-field metrics (exact match, date, amount, GSTIN, line items, evidence coverage, false/missed exception). Separate command; never in the dev loop.
- **Accept:** `uv run python -m evals.run --dataset gold-v1` produces per-field report; CI job is nightly/manual only.
- **Phase:** EVAL · **Deps:** T-2.3 stub (T-2.5 real provider deferred to Gate V by founder decision; gold set measures stub fidelity until then)

### T-2.7 — Classification result handling — ✅ DONE
- **Scope:** supported-type allow-list, confidence threshold → REVIEW_REQUIRED, UNKNOWN never guessed, classification record persisted.
- **Accept:** ambiguous doc → `UNSUPPORTED_DOCUMENT` exception + review, no fabricated type.
- **Phase:** UNIT · **Deps:** T-2.2,T-2.3

---

## M3 — Deterministic validation, duplicates, exceptions

### T-3.1 — Rules engine core — ✅ DONE (`7ed1378`)
- **Scope:** rule protocol, registry by id+version, Decimal arithmetic, configurable tolerances, result serialization, `ruleset_version` frozen per run.
- **Accept:** same input+version → byte-identical results; tolerance boundary tests; engine imports no LLM code.
- **Phase:** UNIT · **Deps:** T-2.1

### T-3.2 — Rules VAL-001…VAL-010 — ✅ DONE
- **Scope:** required fields, date validity, period plausibility, GSTIN format/checksum, supplier match, line totals, tax reconciliation, grand total, duplicate hook, supporting-doc hook.
- **Accept:** spec §12.2 validation cases pass; mismatch → exception with evidence (expected/extracted/difference) and never a fraud claim.
- **Phase:** UNIT · **Deps:** T-3.1

### T-3.3 — Duplicate detection — ✅ DONE (`623effa`)
- **Scope:** candidate scoring on sha256, supplier GSTIN, invoice number, date, amount, client; never auto-delete/reject; deterministic ordering.
- **Accept:** exact hash + invoice match flagged; credit note / revised invoice stays reviewable; no deletion path exists.
- **Phase:** UNIT · **Deps:** T-3.2

### T-3.4 — Exception lifecycle — ✅ DONE
- **Scope:** migration for `exceptions`; creation idempotent per (document, code, extraction version); state machine §6.3; resolution requires note; critical cannot be silently dismissed.
- **Accept:** retry of same validation creates no duplicate OPEN exception; dismiss without note → 422; reopen emits audit.
- **Phase:** INTEGRATION · **Deps:** T-3.3,T-0.7

### T-3.5 — Exception + task API — ✅ DONE
- **Scope:** list/detail/patch/resolve/reassign; task create/patch with §6.4 state machine; due dates; permission checks.
- **Accept:** assignment restricted to tenant members; bookkeeper can resolve only assigned; cancelled task requires reason.
- **Phase:** CONTRACT · **Deps:** T-3.4,T-0.6

### T-3.6 — Exceptions UI — ✅ DONE
- **Scope:** list with severity/age/owner filters, detail drawer, resolve/reassign actions.
- **Accept:** Playwright: resolve an exception with a note → status updates and audit entry visible.
- **Phase:** E2E · **Deps:** T-3.5,T-1.8

---

## M4 — Human operations (review, correction, approval, export)

### T-4.1 — Review bundle API — ✅ DONE (`d778dcc`)
- **Scope:** single endpoint returning document, version, extraction + per-field evidence, validation run, open exceptions, prior corrections, client/period.
- **Accept:** reviewer sees evidence for each field; bookkeeper role gets read scoped to assignment.
- **Phase:** CONTRACT · **Deps:** T-3.5,T-2.3

### T-4.2 — Correction flow — ✅ DONE
- **Version semantics (founder review decision):** `document_versions` tracks uploaded source-file versions only. Corrections are immutable ledger entries against a source extraction; effective corrected data = extraction replayed with all its corrections in order. Approval snapshots pin that effective extraction (corrected fields lose extractor confidence) plus `corrections_applied` ids and the source `document_version_id`. Review bundle exposes version (file) + extraction (original) + corrections separately, so provenance is never ambiguous. (`be16c44`)
- **Scope:** correct fields → immutable `document_corrections` ledger entry against the source extraction (no new `document_versions` row — those track uploaded source files only; see Version semantics above), re-run validation on the effective corrected data, audit before/after, invalidate stale approvals.
- **Accept:** corrections are additive; original extraction retained; approved doc returns to REVIEW_REQUIRED on correction.
- **Phase:** INTEGRATION · **Deps:** T-4.1,T-3.4

### T-4.3 — Approval — ✅ DONE (`620278d`)
- **Scope:** `POST /documents/{id}/approvals` with APPROVE/REJECT/RETURN; permission + optimistic concurrency (version/etag); immutable approval + approved snapshot; audit.
- **Accept:** bookkeeper 403; stale version 409; already-approved silent change rejected; every decision audited.
- **Phase:** INTEGRATION · **Deps:** T-4.2,T-0.6

### T-4.4 — Export — ✅ DONE (`324d603`) **← vertical slice gate**
- **Scope:** approval-gated export job; immutable snapshot + hash; CSV and JSON; idempotency key; status PENDING→SUCCEEDED/FAILED; only mark EXPORTED after success.
- **Accept:** unapproved export 403; duplicate request → one export; storage failure leaves APPROVED + explicit error.
- **Phase:** INTEGRATION · **Deps:** T-4.3,T-1.1

### T-4.5 — Review workspace UI — ✅ DONE (`73e07b5`) **← vertical slice gate**
- **Scope:** split view (§11.1): viewer left; fields/confidence/evidence/validation right; approve/return/reject; correction editor; keyboard shortcuts.
- **Accept:** Playwright full vertical slice e2e (spec §12.5) green.
- **Phase:** E2E · **Deps:** T-4.4

### T-4.6 — Checklists (FR-013) — ✅ DONE (`8877f02`)
- **Scope:** template + template item + client checklist + item status + evidence links; per-client/per-period instantiation; readiness computation.
- **Accept:** missing mandatory item reported; waived requires reason + permission; readiness matches item states.
- **Phase:** INTEGRATION · **Deps:** T-4.5

### T-4.7 — Follow-ups (P1) — ✅ DONE (`46d5d57`)
- **Scope:** draft → approve → send → delivery → response → close; channel adapter (email stub); AI may draft text only, never amounts/dates; duplicate response cannot close twice.
- **Accept:** unapproved follow-up cannot send; duplicate webhook no-op; close requires linkage to received document.
- **Phase:** INTEGRATION · **Deps:** T-4.6

### T-4.8 — Checklist + follow-up UI — ✅ DONE (`f13a030`)
- **Scope:** period checklist screen, missing-item badges, follow-up history.
- **Accept:** Playwright: mark item received → readiness updates.
- **Phase:** E2E · **Deps:** T-4.7

---

## M5 — Reporting, dashboard, audit search

### T-5.1 — Dashboard summary API — ✅ DONE (`d98b0e8`)
- **Scope:** counts/aging for received, awaiting review, open exceptions, overdue tasks, client readiness, processing time; tenant-scoped aggregates with indexes.
- **Accept:** numbers reconcile against fixture data; queries use indexes (EXPLAIN check).
- **Phase:** INTEGRATION · **Deps:** T-4.5

### T-5.2 — Metric snapshots + ROI — ✅ DONE (`e03aebe`)
- **Scope:** `metric_snapshots`; baseline vs actual per §14 (processing time, exception rate, rework, throughput, SLA, cost/doc); ROI formulas as pure functions.
- **Accept:** formula tests with worked examples; nil volume handled; hours ≠ cash savings enforced in output shape.
- **Phase:** UNIT · **Deps:** T-5.1

### T-5.3 — Audit search API — ✅ DONE (`debe191`)
- **Scope:** filter by actor/action/resource/date, cursor pagination, permission-gated (limited roles).
- **Accept:** bookkeeper 403; reverse-chronological stable ordering.
- **Phase:** CONTRACT · **Deps:** T-0.7

### T-5.4 — Dashboard + reporting UI — ✅ DONE (`db8128b`)
- **Scope:** overview KPIs, client readiness, processing performance, ROI report, audit log page.
- **Accept:** Playwright smoke per page; loading/empty/error states.
- **Phase:** E2E · **Deps:** T-5.2,T-5.3

---

## M6 — Pilot readiness

### T-6.1 — Security test suite — ✅ DONE (`a591c0f`)
- **Scope:** all 12 cases from §12.4 as automated tests (RLS, IDOR, privilege escalation, expired session, direct storage URL, SQLi, prompt injection, audit tamper, log leakage, cross-tenant search).
- **Accept:** 12/12 green in CI; zero cross-tenant successes.
- **Phase:** INTEGRATION · **Deps:** T-4.5

### T-6.2 — Chaos / failure-path suite — ✅ DONE (`3c3fe1c`)
- **Scope:** spec §12.3 cases: storage-up/DB-down, worker kill mid-extraction, duplicate queue delivery, OCR timeout, invalid JSON, rollback, export outage, duplicate email response.
- **Accept:** each case asserts the documented invariant, no orphaned records.
- **Phase:** INTEGRATION · **Deps:** T-4.4

### T-6.3 — Observability + ops — ✅ DONE (`a51aaa1`; /metrics refresh seam via MetricsMiddleware, no main.py change needed)
- **Scope:** OTel traces across API→worker→provider, DLQ depth metric, queue lag, latency/cost per document, error tracking hook, structured log retention, kill switch for automated processing.
- **Accept:** one trace spans API→worker→provider; kill switch stops new processing without data loss.
- **Phase:** INTEGRATION · **Deps:** T-5.1

### T-6.4 — CI/CD + deploy templates — ✅ DONE (`0ece0e9`; templates validated locally, no GitHub Actions run yet — first run occurs on push/PR evaluation by founder)
- **Scope:** GitHub Actions (lint/type/unit/integration/security/e2e), branch protection doc, Dockerfiles, staging compose/env templates, migration rollback job, nightly eval workflow.
- **Accept:** all jobs green on PR; a deliberately failing gate blocks merge.
- **Phase:** INTEGRATION · **Deps:** T-6.1,T-6.2

### T-6.5 — Backup/restore + runbook — ✅ DONE (`67f4803`; drill PASS ×2 on 2026-12-12)
- **Scope:** `pg_dump` schedule, restore drill, object-storage lifecycle, migration rollback procedure, incident/DLQ runbook.
- **Accept:** restore into a clean DB verified by row-count + checksum; runbook executed once.
- **Phase:** INTEGRATION · **Deps:** T-6.4

### T-6.6 — Docs pack + ADRs — ✅ DONE (docs pack committed with this checkpoint)
- **Scope:** §19 artifacts: PRD, ARCHITECTURE, DATA_MODEL, ERD, API_SPEC (OpenAPI export), STATE_MACHINES, SOP, VALIDATION_RULES, RBAC_MATRIX, SECURITY, AI_EVALUATION, TEST_PLAN, RUNBOOK, DEPLOYMENT, PILOT_PLAN, ROI_MODEL, CHANGELOG, DECISIONS (ADR-001…010).
- **Accept:** each doc has an owner-facing purpose and matches implemented behavior (spot-checked).
- **Phase:** UNIT · **Deps:** T-6.5

---

## Phase P — commercial product (post-freeze)

**Objective changed 2026-12-14.** The goal is no longer more capability.
It is one painful workflow, one identifiable buyer, one measurable
outcome, one repeatable inbound motion. Product boundaries:
`docs/PRODUCT_SCOPE.md`. Pilot definition: `docs/PILOT_GUIDE.md`.

**Rule:** new code is allowed only to (a) run or demonstrate the pilot
workflow, or (b) fix a defect found by evidence. Feature ideas that are
not pilot-driven are declined.

### P-0.1 Freeze the MVP product scope — ✅ DONE
- **Scope:** `docs/PRODUCT_SCOPE.md` — ICP hypothesis, buyer/users/pain,
  single workflow, supported document population, explicit out-of-scope
  list, production-grade matrix, claims discipline, change control.
- **Test phase:** n/a (documentation); gates re-run green.
- **Acceptance:** every claim in the doc is traceable to code/tests/docs;
  unproven items marked unproven.

### P-0.2 Pilot definition and decision gate — ✅ DONE
- **Scope:** `docs/PILOT_GUIDE.md` — one-firm offer template, baseline
  first, permissioned corpus + split freeze, independent ground truth
  with second reviewer, held-out DIEF, three-axis decision rule
  (workflow value / integrity / extraction quality), never-promised list.
- **Acceptance:** success and failure outcomes both defined; no accuracy
  claim permitted before the held-out run.

### P-0.3 Reproducible demo experience — ✅ DONE
- **Scope:** `scripts/demo.sh {up|down|reset|status|seed}` (own compose
  project `ledgerops-demo`, ports 5444/6391/8010/3010, state in `.demo/`),
  `docker-compose.demo.yml`, `scripts/demo_seed.py`, five synthetic
  invoices in `demo/documents/` with stub fixtures in
  `demo/fixtures/extraction.json`, `docs/DEMO_WALKTHROUGH.md`.
- **Evidence (verified locally 2026-12-14, not asserted):** `demo.sh reset
  && demo.sh up` from clean volumes; seeded end state read back from the
  API — clean + duplicate-original `VALIDATING` with zero issues,
  `duplicate-resubmitted` `VAL-009`, `missing-total` `VAL-001`,
  `total-mismatch` `VAL-008`; web on 3010 and API on 8010 return 200.
  `tests/unit/test_demo_assets.py` pins payload hashes, fixture keys, and
  that each scenario carries exactly its intended defect (including no
  accidental `VAL-007` line-tax mismatch).
- **Acceptance:** one command starts and seeds, one command wipes; no paid
  API or real credential; deterministic stub extraction.

### P-0.4 Product proof assets from the running app — 🔄 PARTIAL
- **Scope:** real screenshots (documents list, invoice review with
  evidence and issues, exceptions list, audit trail) captured from the
  running demo; a short workflow recording. No generated mockups may
  substitute.
- **Evidence:** four screenshots captured from the demo and committed in
  `docs/screenshots/` (documents list; invoice review showing the
  `VAL-001` issue; exceptions list; audit trail), plus an animated
  16:9 workflow diagram in `docs/diagrams/purchase-invoice-workflow.svg`
  (linked at the top of the README). The diagram is an animated
  illustration of the workflow, not a recording of the running app;
  the 60–90s app recording was skipped by decision (2026-12-14) and
  remains optional.
- **Acceptance:** every asset is traceable to a running build; captions
  state that data is synthetic.

### P-0.5 Repository as proof + landing copy — 🔄 PARTIAL
- **Scope:** `docs/DEMO_WALKTHROUGH.md`, `docs/LOCAL_SETUP.md`,
  one-page landing copy aimed at firm owners (problem-first, not
  stack-first), pilot CTA.
- **Evidence:** walkthrough and local setup are delivered; the
  problem-first landing copy with the pilot CTA is still outstanding.
- **Acceptance:** a non-developer can follow the walkthrough; no
  production-readiness or accuracy claim appears.

### P-0.6 Deployment readiness — ⏳ TODO (founder credentials required)
- **Scope:** configure `DEPLOY_*` secrets in a controlled environment,
  verify Stage-2 observability against the deployed API and worker,
  root-cause the E2E flake below.
- **Acceptance:** deploy job green on `main` with real secrets; metrics
  scraped from deployed processes; flake explained and fixed or converted
  to a deterministic assertion.

### P-0.7 Real-corpus evaluation report — ⛔ BLOCKED
- **Blocker:** permissioned representative documents (nothing may be
  fabricated). Intake via `scripts/intake_corpus.py`, split freeze,
  held-out DIEF against frozen thresholds.

## Production-readiness gaps (open)

| Gap | Status | Evidence |
|---|---|---|
| Extraction accuracy on real documents | Unproven | thresholds frozen 2026-12-12; corpus pending (`corpus_has_real_documents: false`) |
| Deployment environment | Not configured | `Deploy (production template)` fails loudly on unset `DEPLOY_*` secrets (run `49074268167`) |
| Observability on real targets | Config-validated only | `promtool check rules`/`check config` pass; no live Prometheus/Grafana target yet |
| E2E stability | Open defect (masked by CI retry) | see below |
| GitGuardian external check | Fails on documented local-dev defaults | no real credential committed (independently verified pre-merge) |

**E2E flake record (must not be reported as green-on-first-attempt):**
run `49074268167` on `main`, 13 tests, 1 flaky —
`e2e/exceptions.spec.ts:34` ("validation exception appears, resolves with
a note, and audits") failed attempt 1 at the login helper's
`expect(page).toHaveURL(/\/clients$/)` with received
`http://localhost:3000/login`; the retry passed. An
`UNAUTHENTICATED` 401 on `GET /api/auth/me` immediately followed by
`POST /api/auth/refresh` 401 (`MISSING_REFRESH_TOKEN`) was logged adjacent
to the failure window. Not root-caused; `retries: 1` in
`apps/web/playwright.config.ts` currently conceals it. Fix belongs to
P-0.6.

---

## Sequencing gates

1. **Gate A (M0):** tenant isolation + RBAC proven by tests. Nothing proceeds until RLS is green.
2. **Gate B (M1):** upload → storage → queue → audit works with idempotent retry.
3. **Gate C (M3):** validation + exceptions deterministic on fixtures.
4. **Gate V (T-2.5):** real provider integration APPROVED at `6a62d81` (2026-12-11) after three remediation rounds (failure taxonomy + ledger, fenced run claims, timeout/thread lifecycle + cancellation-safe deterministic errors). Vertical slice had been approved earlier at `7c679b4`.
5. **Gate D (M6):** security + chaos suites green, then pilot deployment.

## Explicitly deferred (do not build)

Per spec §18: multi-agent orchestration, autonomous bookkeeping, GST
filing, payment processing, bank reconciliation, general workflow
builder, WhatsApp, custom OCR model, accounting-system sync (CSV/JSON
only until a pilot customer picks one).

## Known risks / gotchas

- **RLS + connection pooling:** `SET LOCAL app.tenant_id` must be per transaction, and every session must set it or RLS returns zero rows. Test the missing-context path.
- **Celery + async SQLAlchemy:** API and worker will use different session types over shared models. Keep one model layer; never share sessions across the boundary.
- **Money handling:** any float in the extraction/correction path is a correctness bug; enforce at the schema boundary.
- **Duplicate detection false positives:** credit notes and revised invoices legitimately reuse numbers — never auto-resolve.
- **AI nondeterminism in tests:** all unit/integration tests use the stub adapter; real provider only via cassette/EVAL phase.
- **Prompt injection:** document text is untrusted; no tool execution, no URL fetching from extracted content.
- **Pydantic/VAL rules versioning:** once a validation run is stored, its ruleset version must never change meaning.
- **Scope creep:** no UI polish before the vertical slice is green.

## Open decisions

None blocking. Resolved 2026-12-10:

1. ~~AI provider~~ → stub + Tesseract only until Gate V.
2. ~~Auth~~ → self-hosted JWT + argon2id.
3. ~~UI timing~~ → alongside each milestone.

Re-opened only if the vertical slice review demands a real provider or
managed identity.
