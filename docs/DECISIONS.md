# LedgerOps Decision Record (ADR-001…010)

_Purpose: why the system is shaped the way it is, reconstructed from the
locked decisions in `IMPLEMENTATION_PLAN.md` and the code/commits that
enforce them. Each ADR: context, decision, consequences, status. No ADR
below authorises weakening [DATA_INTEGRITY_ARCHITECTURE.md](DATA_INTEGRITY_ARCHITECTURE.md)._

---

## ADR-001 — Monorepo shape per spec §5.2

- **Context:** One deployable product (API + worker + web) sharing
  contracts; parallel workstreams in M0–M6 needed disjoint file ownership
  with frozen interfaces (`IMPLEMENTATION_PLAN.md` "Locked technical
  decisions", "Parallel execution strategy").
- **Decision:** Single monorepo: `apps/api`, `apps/worker`, `apps/web`,
  `backend/` (domain/application/infrastructure/validation), `contracts/`,
  `migrations/`, `tests/`, `infrastructure/`, `docs/`, `evals/`. One
  migration owner at a time; contracts frozen before dependents start.
- **Consequences:** Cross-process types must cross via generated artifacts
  (OpenAPI → TS types; extraction JSON Schema committed + equality-tested).
  `contracts/api/` and `contracts/events/` remain empty placeholders —
  the normative API contract is generated OpenAPI, not hand-kept schemas.
  Shared-file edits (lockfiles, `apps/api/main.py`, Alembic env) are
  serialised integration tasks.
- **Status:** Accepted (locked 2026-12-10); in force at `5e740ea`.

## ADR-002 — PostgreSQL + RLS with a dual-role model

- **Context:** Multi-tenant financial data; pooling must not leak tenant
  context; service-layer filters alone are one bug away from a breach.
- **Decision:** PostgreSQL 17, UUID PKs, JSONB, `timestamptz`. Two roles:
  migration owner + non-superuser `ledgerops_app` (`NOLOGIN` until
  `scripts/bootstrap_roles.py` activates it). RLS fail-closed predicate on
  `app.tenant_id` (transaction-local `set_config(..., true)`), tenant-
  composite FKs, plus explicit `tenant_id` filters in services. Owner
  engine confined to migrations and worker relay/claim paths; the API
  never receives owner credentials. Firms provisioned only via owner CLI;
  invites via one narrow `SECURITY DEFINER` function (migration `0007`
  removed broad app-role INSERTs on `tenants`/`users`).
- **Consequences:** Missing context ⇒ zero rows (visible in tests as
  fail-closed behaviour); every new tenant table must ship RLS + grants in
  its migration; privileged paths (relay, claims, provisioner) need the
  owner connection deliberately. Verified by Gate A (`db1dcbe`,
  `f350fab`) and the security suite — see [SECURITY.md](SECURITY.md).
- **Status:** Accepted; Gate A APPROVED 2026-12-10.

## ADR-003 — RustFS (S3-compatible) over the originally-scoped MinIO

- **Context:** T-0.1 scope named MinIO in local compose, but the delivered
  local stack reports RustFS healthy (`IMPLEMENTATION_PLAN.md` T-0.1
  result: postgres/redis/rustfs on 5434/6381/9002; S3 roundtrip proven).
- **Decision:** Storage behind a `StorageBackend` protocol with two
  implementations — local FS (dev/unit) and S3-compatible RustFS
  (integration/staging) — content-addressed keys
  `{tenant_id}/{sha256[:2]}/{sha256}`, private bucket, 60 s presigned
  GETs only after authorization. `docker-compose.yml` runs
  `rustfs/rustfs:latest` with a one-shot `objectstore-perms` chown
  (RustFS runs as UID 10001).
- **Consequences:** Backend swap stays behind the protocol; floating
  `latest` tags must be digest-pinned before production
  ([DEPLOYMENT_CI.md](DEPLOYMENT_CI.md)); presigned-URL behaviour is
  backend-specific and tested, not assumed. No public object URLs anywhere.
- **Status:** Accepted; in force since T-0.1 (`5291e6e`, `272b7a4`).

## ADR-004 — Transactional outbox with an owner-role relay

- **Context:** Intake must not lose work if the broker/worker is down, and
  must not enqueue phantom events for rolled-back transactions
  (dual-write problem).
- **Decision:** Domain writers INSERT `outbox_events` inside the business
  transaction. A beat-driven relay (every 5 s, worker process only)
  claims rows `FOR UPDATE SKIP LOCKED` over the **owner** connection
  (cross-tenant publisher by design; API process never holds these
  credentials), publishes via registered Celery routes, marks DONE;
  failures back off exponentially, unknown event types and exhausted
  attempts (5) fail visibly as `FAILED`, never dropped silently.
  Consumers dedupe via `processed_events` PK.
  (`backend/application/services/outbox_relay.py`, `apps/worker/outbox_tasks.py`.)
- **Consequences:** At-least-once delivery to Celery regardless of broker
  health at write time; relay is a privileged component to protect in
  deployment (separate worker credentials); unrouted events surface in
  the table, not in lost work.
- **Status:** Accepted; T-1.5 `15671d7`, Gate B evidenced (`e22edc9` area).

## ADR-005 — Claim fencing for concurrent workers

- **Context:** Celery redelivery, worker crashes, and takeover races can
  run two executions of the same run/message; last-writer-wins would
  corrupt financial state (proven necessary by Gate B remediation rounds).
- **Decision:** Every claimable unit (`processing_runs`, migration `0025`;
  `integration_message_claims`/`integration_attachment_ingestions`,
  migrations `0014`/`0015`) carries a per-execution random token +
  monotonic generation + 60 s lease, renewed by a 15 s heartbeat thread
  for runs. Takeover only after lease expiry/release, via generation CAS;
  **every** persist/finish/ledger path re-checks token+generation in its
  own transaction; fenced-out executions ack as stale and commit nothing.
  Partial unique indexes enforce ≤1 active run per document and single
  message/attachment ownership.
- **Consequences:** Duplicate delivery is safe by construction (chaos
  suite asserts single-owner outcomes); debugging stale executions means
  reading claim fields, not deleting rows; timeouts are layered
  provider 60 s < lease discipline < soft 300 s < hard 360 s.
- **Status:** Accepted; Gate B remediations `7362c9d`…`fb266b7`, Gate V
  `aae2403`, `6a62d81`.

## ADR-006 — Stub-default provider protocol; live provider opt-in

- **Context:** Founder decision A (revised): stub extractor + Tesseract
  only, no paid AI before Gate V and none required after (plan approval
  decisions). Tests must be deterministic and credential-free.
- **Decision:** `DocumentExtractor`/`OCRProvider` protocols
  (`backend/infrastructure/ai/protocols.py`) with a fixture-driven stub
  keyed by content SHA-256 as the **default** (`AI_PROVIDER=stub`);
  OpenRouter adapter selected only via factory env config, egress
  allow-listed to `https://openrouter.ai`, Celery owns retries (adapter
  attempts = 1 in production wiring), failure taxonomy
  config/output/transient drives retry-vs-terminal behaviour. Tests pin
  the stub by scrubbing provider env (`tests/conftest.py`).
- **Consequences:** CI/dev need no keys or network; real-provider quality
  is *not* implied by stub results (gold-v1 = plumbing fidelity,
  [AI_EVALUATION.md](AI_EVALUATION.md)); provider choice is operator-global
  env config — per-tenant provider/consent governance remains open.
- **Status:** Accepted; T-2.3 `cbdbaf6`, Gate V APPROVED `6a62d81`
  (2026-12-11) with stub still default.

## ADR-007 — Correction ledger + snapshot approvals (no history mutation)

- **Context:** Reviewers must fix extractor mistakes without destroying
  evidence; exports must reproduce exactly what was approved
  (founder review decision recorded at T-4.2, `be16c44`).
- **Decision:** `document_versions` tracks uploaded source files only.
  Corrections are immutable `document_corrections` ledger entries against
  a source extraction (field, before/after, actor); effective data =
  original extraction replayed with corrections in order (corrected
  fields lose extractor confidence). Approvals pin that effective
  extraction + `corrections_applied` ids + source `document_version_id`
  into immutable `approved_data`; exports render **only** from a live,
  un-superseded snapshot. Reprocessing creates new runs/extractions and
  never rewrites an approved snapshot.
- **Consequences:** Byte-stable export hashes; approval invalidation on
  correction is explicit (`APPROVED → REVIEW_REQUIRED`); audit/lineage
  questions ("what did the reviewer see?") are answerable from rows.
- **Status:** Accepted; T-4.2 `be16c44`, T-4.3 `620278d`, T-4.4 `324d603`.

## ADR-008 — Mockoon Gmail simulation; real providers deferred

- **Context:** Email intake (P1) must be proven (duplicate/invalid/429/
  500/missed-notification behaviour) without live Gmail credentials or a
  polling-primary design (founder-approved scope, T-1.9 mandate).
- **Decision:** Provider-neutral contract + Mockoon env
  (`infrastructure/mockoon/gmail.json`, compose `mock-gmail` :3001):
  notification-only webhook authenticated per connection record,
  worker fetches via adapter into the shared upload pipeline, history
  reconciliation + watch renewal tasks, IMAP retained as disabled-by-
  default fallback (no 60 s beat). Staging template keeps Mockoon;
  production must remove it and supply real credentials.
- **Consequences:** Gate B evidence needs no external accounts; simulated
  failure modes are fixtures, not live-provider guarantees; tenant
  authority stays the `integration_connections` row.
- **Status:** Accepted; T-1.9 `d5140d9`, Gate B APPROVED 2026-12-11.

## ADR-009 — REPEATABLE READ for frozen metric snapshots

- **Context:** A snapshot aggregates the dashboard through several
  statements; under READ COMMITTED each statement sees a different
  committed state, so a "frozen" pilot comparison could mix pre- and
  post-write values (D1 checkpoint review finding).
- **Decision:** Snapshot creation computes the summary inside one
  dedicated REPEATABLE READ transaction (short-lived engine,
  `SET TRANSACTION …` first, tenant RLS context set), then inserts the
  frozen row in the caller's transaction with its audit event. The live
  dashboard endpoint remains READ COMMITTED point-in-time.
  (`backend/application/metrics/snapshots.py`, fix `5e740ea`.)
- **Consequences:** Snapshot numbers are mutually consistent and
  reproducible; creation pays a second connection/engine per call
  (acceptable at snapshot rates); reads/writes elsewhere unaffected.
- **Status:** Accepted; D1 follow-up `5e740ea`.

## ADR-010 — CI/deploy files are templates, not executed production deploys

- **Context:** T-6.4 must prove pipeline shape without a host, domain, or
  production secrets in the repo; branch protection is a human-applied
  GitHub setting CI cannot self-apply.
- **Decision:** `.github/workflows/*.yml`, Dockerfiles and
  `infrastructure/compose.staging.yml` are committed templates validated
  locally (YAML/compose rendering, image builds). The deploy job fails
  loudly when `DEPLOY_*` secrets are unset; test jobs need no repository
  secrets. Documentation must describe results as "see PR checks", never
  as green-by-claim ([DEPLOYMENT_CI.md](DEPLOYMENT_CI.md) is normative here).
- **Consequences:** First real Actions run happens on PR evaluation by
  the founder; production use additionally requires digest-pinned images,
  a TLS front (app ports bind loopback), host `.env.staging`, removal of
  `mock-gmail`, and applied branch protection. None of that is claimed done.
- **Status:** Accepted; T-6.4 `0ece0e9`, OCR-runner fix `f128555`.
