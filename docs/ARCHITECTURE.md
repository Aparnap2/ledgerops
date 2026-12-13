# LedgerOps Architecture

_Purpose: the owner-facing system map — what runs where, how a document
flows, and which decisions constrain the design. Verified against code at
`5e740ea` (migration head `0028`) on 2026-12-12. Integrity rules that
every component below must obey live in
[DATA_INTEGRITY_ARCHITECTURE.md](DATA_INTEGRITY_ARCHITECTURE.md); this
document does not restate them as optional guidance._

## System context

LedgerOps is a multi-tenant document-processing workflow for accounting
firms: intake → classification → extraction → deterministic validation →
human review/correction → approval → export, with an append-only audit
trail. One vertical slice (purchase-invoice upload to approved export) is
implemented end to end; see [CHANGELOG.md](CHANGELOG.md) for the milestone
record (`IMPLEMENTATION_PLAN.md` is the task source of truth).

Actors: firm staff (`OWNER`…`AUDITOR`, see [RBAC_MATRIX.md](RBAC_MATRIX.md))
working on behalf of their client organisations; SYSTEM actors are the
worker pipeline and may never approve or export.

## Monorepo layout

| Path | Contents |
|---|---|
| `apps/api/` | FastAPI app (`main.py`), routes per resource (`routes/*.py`), auth dependencies, CSRF/origin guard, error envelope |
| `apps/worker/` | Celery app and tasks: processing, outbox relay, integrations, email poll, DLQ recording |
| `apps/web/` | Next.js App Router frontend; typed API client generated from OpenAPI (`lib/api/openapi.json`, `lib/api/schema.d.ts`) |
| `backend/` | Domain (`domain/`), application services/use cases/policies/metrics (`application/`), infrastructure adapters (`infrastructure/`), deterministic validation (`validation/`) |
| `contracts/` | Frozen extraction contract (`extraction/models.py` + committed `schema.json`); `api/` and `events/` are empty `.gitkeep` placeholders — the normative API contract is the generated OpenAPI (see [API_SPEC.md](API_SPEC.md)) |
| `migrations/` | Alembic revisions `0001`–`0028`; head `0028_metric_snapshots` |
| `evals/` | Gold-set evaluation harness (stub-fixture fidelity; see [AI_EVALUATION.md](AI_EVALUATION.md)) |
| `infrastructure/` | Dockerfiles (`docker/`), staging compose template, Mockoon Gmail env (`mockoon/gmail.json`) |
| `tests/` | `unit/`, `integration/` (+ `chaos/`), `security/`, `e2e/` seed helpers (see [TEST_PLAN.md](TEST_PLAN.md)) |
| `scripts/` | `gates.sh`, `bootstrap_roles.py`, `export_openapi.py`, `backup_restore_drill.sh` |

## Runtime topology

| Component | Role | Verified source |
|---|---|---|
| PostgreSQL 17 | System of record; RLS backstop via non-superuser `ledgerops_app`; owner engine used only by worker relay/claim paths | `docker-compose.yml` (`postgres:17-alpine`, host port 5434); `migrations/versions/0002_rls_foundation.py`; [DATA_MODEL.md](DATA_MODEL.md) |
| Redis 7 | Celery broker/backend (host port 6381); AOF `everysec` in local compose | `docker-compose.yml`; `apps/worker/celery_app.py` |
| RustFS (S3-compatible) | Private object storage for documents/exports (host ports 9002/9003); local-FS backend for dev/unit | `docker-compose.yml` (`rustfs/rustfs:latest`, volume UID 10001 via one-shot `objectstore-perms`); `backend/infrastructure/storage/` |
| API (`apps/api/main.py`) | HTTP surface; one DB transaction per request; tenant context set transaction-locally | `backend/infrastructure/database/session.py` (`set_config(..., true)`) |
| Worker + beat (`apps/worker/`) | Celery tasks; beat schedules outbox relay every 5 s and integration reconcile/renew daily | `apps/worker/celery_app.py` (`beat_schedule`) |
| Web (`apps/web/`) | Next.js production build served to browsers; tokens only in httpOnly cookies | `apps/api/auth/cookies.py`; `apps/web/playwright.config.ts` |
| Mockoon | Local Gmail simulation only (`mock-gmail`, host port 3001); staging template keeps it, production must remove it | `infrastructure/mockoon/gmail.json`; [DEPLOYMENT_CI.md](DEPLOYMENT_CI.md) |
| OpenRouter (optional) | Only live AI provider; opt-in via `AI_PROVIDER=openrouter`, egress allow-listed to `https://openrouter.ai`; stub is the default | `backend/infrastructure/config.py`; `backend/infrastructure/ai/factory.py` |

There is no executed production deployment in this repository: CI/deploy
files are templates validated locally (see [DEPLOYMENT_CI.md](DEPLOYMENT_CI.md)
and [TEST_PLAN.md](TEST_PLAN.md) — Actions results for the current PR are
GitHub Actions green on head `67f4803`, see PR checks).

## Request and worker flows

**Synchronous request.** `RequestContextMiddleware` (ids) →
`OriginGuardMiddleware` (non-safe methods need absent/allowed `Origin`) →
auth dependencies re-resolve session + ACTIVE membership per request and
check one permission → handler → service writes business rows **and** the
audit row in the same transaction → global error envelope on failure
(`apps/api/errors.py`). Tenant id is never accepted from a request body.

**Document pipeline (async).** Upload streams bytes to staging while
hashing, size-capping (25 MiB default, `Settings.max_document_bytes`) and
sniffing magic bytes, then inserts document + version + audit + outbox
event in one transaction (`backend/application/services/documents.py`).
The beat-driven relay (`backend/application/services/outbox_relay.py`,
owner-role connection, `FOR UPDATE SKIP LOCKED`) publishes to Celery;
`classify_and_extract` (`apps/worker/processing_tasks.py`) claims the run
under a fenced claim, classifies (≥0.80 confidence + allow-listed type to
auto-process, else parked in `REVIEW_REQUIRED`), extracts through the
provider protocol, then validates deterministically
(`backend/application/services/exceptions.py:run_validation`). Issues
create exceptions and park the document for review; clean results still
wait for a human approval — no state auto-approves.

**Human operations.** Review bundle → immutable corrections (ledger
entries replayed over the original extraction) → approval snapshots the
effective extraction → export renders **only from that snapshot** to
CSV/JSON bytes in storage, then flips the document to `EXPORTED` in the
same transaction (`backend/domain/approvals/service.py`,
`backend/application/use_cases/exports/service.py`).

**Email intake (P1).** A per-connection-secret webhook
(`POST /api/integrations/gmail/notifications`, 202) persists deduplicated
receipts; the worker fetches message content through the Gmail adapter
into the same upload pipeline. Tenant authority is the
`integration_connections` row, never the webhook payload.

## Key decisions

Full ADRs are in [DECISIONS.md](DECISIONS.md) (ADR-001…010). The load-bearing
ones for reviewers: dual-role Postgres + RLS (ADR-002), RustFS over MinIO
(ADR-003), outbox + owner-role relay (ADR-004), claim fencing (ADR-005),
stub-default provider protocol (ADR-006), correction ledger + snapshot
approvals (ADR-007), and REPEATABLE READ metric snapshots (ADR-009).

Operations (backup/restore drill, incident quick reference) are in
[RUNBOOK.md](RUNBOOK.md); deploy/CI templates in [DEPLOYMENT_CI.md](DEPLOYMENT_CI.md).
