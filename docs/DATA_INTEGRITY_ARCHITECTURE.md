# LedgerOps Data Integrity Architecture

_Status: living standard, established 2026-12-12 (post-Gate-V wave).
Owner: engineering. Applies to every milestone from M5/M6 onward; changes
to this document require the same review as a contract change._

LedgerOps is fundamentally a data-integrity and controlled-processing
system. It takes imperfect, untrusted financial documents and moves their
data through controlled transformations until that data is reliable enough
to support a human-approved financial operation.

> Engineering objective: preserve data provenance, control every
> transformation, detect uncertainty, prevent unauthorized state changes,
> and produce auditable financial outputs.

## 1. The five principles

1. **Never lose the original evidence.** Every derived value must be
   traceable to its source.
2. **Never trust an AI output merely because it is schema-valid.**
   Validate financial meaning deterministically.
3. **Never silently mutate financial history.** Corrections, approvals
   and reprocessing must preserve lineage.
4. **Never let uncertain data become an approved financial result
   without an explicit control.**
5. **Never optimize processing throughput at the expense of correctness,
   tenant isolation or auditability.**

Every feature, rule, prompt, migration and API in this repository is
evaluated against these five principles. Where a principle is not yet
fully enforced, this document says so explicitly (§9) — gaps are tracked
here, not hidden.

## 2. Canonical lifecycle and transformation contracts

Documents move through one lifecycle. Each arrow is a transformation with
a named owner module, pinned versions, and failure semantics (§7).
No step may skip another; the state machine
(`backend/domain/workflows/state_machine.py`) is the only legal path
between document statuses, and SYSTEM actors are denied APPROVED/EXPORTED
edges by construction.

| Stage | Transformation | Owner | Output (persisted) | Invariants |
|---|---|---|---|---|
| 1 Ingestion | bytes → stored source file + document/version rows | intake/upload (`apps/api/routes/documents.py`, outbox relay) | `documents`, `document_versions`, `processing_runs` (QUEUED), outbox event, audit | Content-addressed storage key; SHA-256 recorded; idempotent claim per (tenant, key); scan-before-commit; compensating delete on failure |
| 2a Processing | bytes → classification | worker `classify_and_extract` + `backend/domain/documents/classification.py` | `classifications` row (+ audit) | ≥0.80 confidence + allow-listed type required to auto-process; UNKNOWN/low-confidence → REVIEW_REQUIRED, type never written |
| 2b Processing | bytes → structured extraction | provider adapter (`backend/infrastructure/ai/`) | `extractions` row with evidenced fields + provider/model/prompt/schema versions + cost/latency | Schema-validated before persistence; extract+VALIDATING transition in one transaction; evidence `source_text` verified against OCR page text (text path) |
| 3 Validation | extraction → deterministic verdict | `backend/validation/` (VAL-001…010), runner in `backend/application/services/exceptions.py` | `validation_runs`, `exceptions` | Pure functions of (extraction, ruleset version); issues → REVIEW_REQUIRED, never silent pass |
| 4 Review | human correction | `backend/application/use_cases/corrections/` | immutable correction ledger entries + revalidation | Corrections never overwrite the extraction; each entry pins extraction, field, before/after, actor (+note); atomic correction+revalidation |
| 5 Approval | human decision | `backend/domain/approvals/` | approval row + immutable effective-data snapshot | Requires APPROVE_DOCUMENTS, expected extraction id, no open HIGH/CRITICAL exceptions; snapshot pins corrected effective extraction + `corrections_applied` + source `document_version_id` |
| 6 Output | snapshot → export/report | `backend/application/use_cases/exports/`, `backend/application/metrics/` | `exports` (from snapshot only), `metric_snapshots` | Export refuses without a live approval over the same snapshot; CSV formula neutralization; ROI keeps capacity (hours) separate from cash |

Supporting entities and their integrity roles: `processing_runs` carry
fenced claims (token + generation + lease, migration 0025);
`provider_calls` is the per-call spend/atribution ledger (migration 0024,
best-effort telemetry — §9); `audit_events` is append-only (grants +
trigger) and written in the business transaction; `tasks`, `checklists`,
`follow_ups` are operational, not financial-truth, records.

## 3. Field-level lineage: what exists today

For any extracted financial field, the system can answer today:

- **Source document/version:** `extractions.document_version_id` →
  `document_versions` (uploaded source file; corrections never create
  versions).
- **Evidence:** each evidenced field carries `page` + `source_text` +
  model-reported `confidence` (contracts `EvidencedInvoiceExtraction`).
- **Producer:** `provider`, `model_name`, `prompt_version`,
  `schema_version` on the extraction row; per-call detail (served model,
  tokens, cost, latency, attempts, error taxonomy) in `provider_calls`.
- **Verification applied:** `validation_runs` (ruleset version pinned)
  over that extraction; evidence `source_text` substring-checked against
  the cited OCR page at extraction time (mismatch drops field confidence;
  wholesale mismatch rejects the output).
- **Correction:** immutable ledger entries (`field`, before/after, actor,
  note, timestamp) referencing the extraction; the effective value is a
  projection replayed over the original, never an in-place edit.
- **Acceptance:** the approval snapshot stores the effective corrected
  extraction plus `corrections_applied` and the source version id, so the
  approved numbers are reproducible byte-for-byte.

**Known lineage gaps (tracked, §9):** OCR page text/artifacts are not
persisted as versioned inputs (evidence is checked at extraction time,
not re-verifiable later against stored OCR); there are no region
coordinates (page + quoted text only); normalization steps taken by the
adapter (e.g. OCR joining, decimal-string parsing) are not logged as
lineage events; vendor-specific normalization does not exist yet.

## 4. Financial semantics

- Money is `Decimal` end-to-end: `NUMERIC(18,4)` columns, decimal strings
  in JSON, `StrictDecimal` contract types that reject floats/bools.
  Floats anywhere in the money path are a correctness bug.
- Arithmetic truth is deterministic code, never the model: line
  reconciliation (qty × unit price), taxable-value sums, tax components
  (CGST/SGST/IGST as separate evidenced fields), grand-total
  reconciliation (VAL-006 family), GSTIN format+checksum (VAL-004),
  required fields/dates/period plausibility, duplicate candidacy
  (multi-signal scoring; candidates are surfaced, **never** auto-resolved
  or deleted — credit notes legitimately reuse numbers).
- Current contract assumptions (explicit): currency is the literal `INR`;
  tax is modelled as exclusive components summing with the taxable value
  to the grand total. Inclusive-tax documents, discounts/charges lines,
  partial payments and multi-currency support are **not yet modelled** —
  they must enter as contract + rule changes with their own VAL coverage,
  not as prompt text.
- Rounding/tolerance lives in the rules (Decimal tolerances per rule);
  a rule's meaning for a stored ruleset version never changes
  retroactively (new meaning = new ruleset version).

## 5. Confidence and uncertainty semantics

- Model-reported confidence is **advisory**. Classification confidence
  gates only auto-processing (threshold 0.80; below → human review).
  Field confidence is stored and displayed; it never approves anything.
- Evidence-based checks override confidence: `source_text` mismatch
  against the OCR page strips field confidence (text path); arithmetic
  reconciliation failures become exceptions regardless of confidence.
- Review priority today is explicit and deterministic: document status,
  exception severity (CRITICAL blocks dismissal), age, assignment.
  A calibrated risk score (OCR quality, reconciliation outcomes, vendor
  history) is **future work** (§9) — until it exists, no score may be
  presented as a probability of correctness.

## 6. Versioning and replay

Pinned per artifact, replayable by construction:

- Extraction: `schema_version` (frozen contracts + committed JSON Schema,
  equality-tested), `provider`, requested + served `model`, prompt
  version per operation, provider-call ledger rows.
- Validation: `ruleset_version` on every run; results are pure functions
  of (extraction, ruleset version, reference data snapshot at run time).
- Corrections/approvals: immutable, append-only; reprocessing creates a
  new run/extraction and never rewrites an approved snapshot (state
  machine + approval guards enforce this; exports read snapshots only).
- Replay rule: re-running history must produce the same verdicts from the
  pinned versions; where an external input (OCR binary, provider model
  alias) cannot be pinned, that limitation is recorded on the artifact
  (e.g. served model captured per call) rather than papered over.

## 7. Failure classification (one taxonomy, every layer)

| Class | Examples | System behavior |
|---|---|---|
| Permanent config | bad API key/model, 4xx≠429/408, OCR binary missing, unsupported MIME, content-filter | Document+run FAILED fast, **no retry**; `ProviderConfigError` |
| Deterministic output | malformed JSON, schema violation, empty/all-null extraction, evidence wholesale mismatch | Document+run FAILED, no retry; human reprocess only; `ProviderOutputError` |
| Transient | 429 (Retry-After honored), 408, 5xx, timeouts, transport errors, empty/glitch envelopes | Single retry owner (Celery; adapter retries disabled by factory); exhaustion → DLQ + terminal FAILED marking |
| Human-review | low-confidence/unsupported classification, validation issues, active claim contention | REVIEW_REQUIRED / already-running ack; never guessed, never forced |

Timeouts are coordinated end-to-end: per-call provider timeout (60s
default) < claim lease discipline (heartbeat-renewed) < task soft limit
(300s, flow deadline at soft−15s) < hard limit (360s). A cancelled
execution — including one whose in-flight call returns a deterministic
error after cancellation — never mutates state (§2 invariants; regression
tests in `tests/unit/test_processing_task_lifecycle.py`).

## 8. Security boundaries

- **Tenant isolation:** Postgres RLS as the backstop (fail-closed
  `app.tenant_id` predicate) + explicit tenant filters + non-superuser
  app role; tenant derived from the run/DB row, never the caller.
  Revoked sessions are rejected per request (DB check, not JWT alone).
- **Untrusted input:** document content is data, never instructions —
  provider prompts separate system/data (`<document>` delimiters, no
  filename), output is schema-constrained with no tools/eval/SQL, and
  evidence is verified against OCR text. Malicious PDFs/images are
  bounded by upload size/type gates and subprocess isolation (OCR argv
  list, no shell).
- **Provider egress:** base URL allow-listed to
  `https://openrouter.ai` in both adapter and Settings; production
  startup validation for provider fields; keys are `SecretStr`, never
  logged, never in errors, never exposed to browser JS. Provider choice
  is operator-global (env) by current design — per-tenant provider/consent
  governance is an open decision (§9), and the ledger is telemetry, not
  billing (§9).
- **Concurrency:** fenced claims (token+generation+lease) on processing
  runs and integration messages; every persist/finish/ledger path
  re-checks ownership in its own transaction; stale workers cannot commit.
- **Exports:** approval-gated, snapshot-only, CSV formula-neutralized.

## 9. Principle → mechanism → evidence → gaps

| Principle | Enforced by | Evidence | Open gaps |
|---|---|---|---|
| 1 Evidence traceability | Evidenced contracts; extraction metadata; correction ledger; approval snapshots | M2–M4 suites; §3 above | OCR artifacts/regions not persisted; normalization not logged; vendor mappings absent |
| 2 Distrust schema-valid AI | Deterministic VAL rules; evidence verification; classification threshold | VAL suite; lifecycle tests | Tax-semantics coverage (inclusive tax, discounts, multi-currency) not modelled |
| 3 No silent history mutation | Immutable corrections; snapshot approvals; state-machine guards; append-only audit | M3/M4 suites; security suite case 10 | — |
| 4 Uncertainty needs a control | REVIEW_REQUIRED parks; CRITICAL-dismiss ban; assigned-only exception handling; human approval gates | M3/M4 suites | Calibrated risk/confidence scoring does not exist; model confidence must never be read as accuracy |
| 5 Correctness > throughput | Idempotency keys; claim fencing; transactional pipelines; single retry owner; kill switch (`PROCESSING_PAUSED`) | Concurrency/chaos suites (T-6.1/T-6.2) | Provider ledger is best-effort (not billing-grade); per-tenant provider quotas/consent absent |

**Evaluation honesty:** the gold-v1 set is synthetic plumbing evidence
(fixture fidelity), not production extraction accuracy. The live-provider
smoke call proved connectivity only. Before any automation level is
raised on provider quality, a representative corpus (real scans,
multi-page, tables, poor quality, rotated pages) must be evaluated
through the protocol path with per-field accuracy, evidence grounding,
latency and cost — the harness supports this; the corpus does not yet
exist (Workstream D).

## 10. Evolution rules

1. Contract changes (extraction schema, VAL rules, lifecycle) require:
   version bump, schema artifact regeneration, hand-authored fixture
   updates, and eval-harness coverage. Golden fixtures are never
   regenerated from the code under test.
2. Money never travels as float; new currency/tax semantics enter as
   contract fields + deterministic rules, with tests, before any prompt
   mentions them.
3. New AI/provider behavior must pass through the provider protocol,
   the failure taxonomy (§7) and the ledger (§2) — no side channels.
4. Any change touching claims, transactions or tenant context requires a
   real-Postgres concurrency test, not only unit mocks.
5. Documentation in this file is updated in the same commit as a change
   to the mechanisms it describes; stale architecture docs are treated
   as defects.

## 11. Relationship to best practices

Conventional distributed-systems practice is used where it solves the
problem (outbox, idempotency, fencing, RLS, append-only audit). The
domain-specific core — evidenced extraction, deterministic financial
validation, immutable correction replay, version-pinned approval
snapshots — exists because accounting documents are ambiguous,
inconsistent and adversarial in ways generic pipelines are not designed
for. New work should be conventional by default and deliberately
domain-specific only where financial correctness demands it.
