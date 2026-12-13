# LedgerOps State Machines

_Purpose: every lifecycle in one place, copied from the enforcing code —
not from aspiration. If a transition is not listed here, the code rejects
it (`409 INVALID_TRANSITION`). Sources:
`backend/domain/workflows/state_machine.py`,
`backend/domain/exceptions/state_machine.py`,
`backend/domain/followups/service.py`, `apps/worker/processing_tasks.py`._

## 1. Document lifecycle (spec §6.1)

Frozen table (`TRANSITIONS`); the file's docstring records three deliberate
processing-failure extensions (RECEIVED→FAILED, CLASSIFYING→FAILED,
VALIDATING→FAILED) beyond the spec diagram.

| From | Allowed targets |
|---|---|
| `RECEIVED` | `CLASSIFYING`, `FAILED` |
| `CLASSIFYING` | `EXTRACTING`, `REVIEW_REQUIRED`, `FAILED` |
| `EXTRACTING` | `VALIDATING`, `FAILED` |
| `VALIDATING` | `REVIEW_REQUIRED`, `APPROVED`, `FAILED` |
| `REVIEW_REQUIRED` | `APPROVED`, `REJECTED`, `FAILED` |
| `APPROVED` | `EXPORTED`, `REVIEW_REQUIRED` |
| `EXPORTED` | `ARCHIVED` |
| `REJECTED` | `ARCHIVED` |
| `FAILED` | `RECEIVED` |
| `ARCHIVED` | — (terminal) |

Guards (`assert_guard`, enforced in `transition_document` with the row
locked `FOR UPDATE` and audited in the same transaction):

| Edge | Guard |
|---|---|
| `→ APPROVED` | USER actor **and** `APPROVE_DOCUMENTS` (incl. the OPERATIONS_MANAGER flag). SYSTEM is denied even with a privileged role attached. Approval service additionally requires the expected extraction id and no open HIGH/CRITICAL exceptions |
| `→ EXPORTED` | USER actor **and** `EXPORT_DOCUMENTS`; the only source state is `APPROVED`, and export reads only a live approval snapshot |
| `FAILED → RECEIVED` | USER actor **and** `UPLOAD_DOCUMENTS` ("authorized retry" — same permission as reprocess). SYSTEM denied |
| all other edges | no human guard (pipeline/automation) |

Which edges the code actually drives today: classification parks
unsupported/low-confidence documents in `REVIEW_REQUIRED` (type never
written); validation issues move `VALIDATING → REVIEW_REQUIRED`
(`run_validation`); a clean validation leaves the document in
`VALIDATING` until a human approves (`VALIDATING → APPROVED` is legal but
nothing automatic takes it); corrections invalidate approvals by moving
`APPROVED → REVIEW_REQUIRED` path via the approval/correction services;
`ARCHIVED` has no in-code driver found at `5e740ea` (edge exists, no
writer) — treat as reserved, not reachable.

## 2. Exception lifecycle (spec §6.3)

| From | Allowed targets |
|---|---|
| `OPEN` | `IN_PROGRESS`, `DISMISSED` |
| `IN_PROGRESS` | `WAITING_FOR_CLIENT`, `RESOLVED` |
| `WAITING_FOR_CLIENT` | `IN_PROGRESS` |
| `RESOLVED` | `OPEN` (reopen) |
| `DISMISSED` | `OPEN` (reopen) |

Guards (`assert_transition_guard`): `RESOLVED` requires a non-empty note
(`422 VALIDATION_ERROR`); `DISMISSED` requires a note **and** is forbidden
outright for `CRITICAL` severity (`409 CRITICAL_DISMISS_FORBIDDEN`);
reopen needs no note. Route layer adds: managers (OWNER/ADMIN/
OPERATIONS_MANAGER) see/act on all; non-managers see own + unassigned
(others' items answer 404) and may act only on their own —
unassigned items are claimed by the actor on resolve
(`apps/api/routes/exceptions.py`).

## 3. Task lifecycle (spec §6.4)

| From | Allowed targets |
|---|---|
| `TODO` | `IN_PROGRESS`, `CANCELLED` |
| `IN_PROGRESS` | `BLOCKED`, `DONE`, `CANCELLED` |
| `BLOCKED` | `IN_PROGRESS`, `CANCELLED` |
| `DONE`, `CANCELLED` | — (terminal) |

Guard: `CANCELLED` from any non-terminal state requires a non-empty
recorded reason (`422 VALIDATION_ERROR`); no other target has a reason
guard. Assignee must be an ACTIVE tenant member (`422
ASSIGNEE_NOT_MEMBER`); assignment changes need `MANAGE_USERS`.

## 4. Follow-up lifecycle (SOP-007, `backend/domain/followups/service.py`)

This machine is enforced in the service (status checks + `409
INVALID_TRANSITION` errors), not a separate `*_TRANSITIONS` table.

| From | Trigger | To | Notes |
|---|---|---|---|
| — | create | `DRAFT` | subject/body stored verbatim; server invents no amounts/dates |
| `DRAFT` | approve | `APPROVED` | stamps approver; anything else 409 |
| `APPROVED` | send (adapter ok) | `SENT` | deterministic stub provider id per attempt |
| `APPROVED` or `SEND_FAILED` | send (adapter raises) | `SEND_FAILED` | failure persisted (committed) before the 502 response; retry allowed |
| `SENT` | delivery callback | `DELIVERED` | idempotent per `(DELIVERY_RECORDED, provider_message_id)` — repeats return current row |
| `SENT` or `DELIVERED` | response callback, no document | `RESPONDED` | idempotent per provider id |
| `SENT`/`DELIVERED` | response callback **with** document | `CLOSED` | via `RESPONDED`; sets `closed_by_document_id`, links checklist evidence |
| `APPROVED`/`SENT`/`DELIVERED`/`RESPONDED` | close endpoint | `CLOSED` | requires a tenant document; re-close with same document is a no-op (200), different document → 409; `DRAFT`/`SEND_FAILED` → 409 |

Duplicate response callbacks cannot close twice: the callback is deduped
before the transition, and `follow_up_events` has a partial unique index
on `(tenant_id, provider_message_id)`.

## 5. Processing-run claim lifecycle

`processing_runs.status ∈ {QUEUED, RUNNING, SUCCEEDED, FAILED, SUPERSEDED}`
(CHECK, migration `0012`); claim fencing added by migration `0025`
(`claim_token`, `claim_generation`, `claim_expires_at`). Enforced in
`apps/worker/processing_tasks.py` (constants at lines 91–94):

| Aspect | Behaviour |
|---|---|
| Claim | From `QUEUED`: CAS to `RUNNING`, fresh random token, `claim_generation + 1`, lease = now + 60 s (`RUN_CLAIM_TTL_SECONDS`). From `RUNNING` only when the lease has expired (or was released): same generation CAS — two concurrent deliveries can never both own the run |
| Heartbeat | Dedicated thread renews the lease every 15 s (`RUN_CLAIM_HEARTBEAT_SECONDS`) while still owner (`token + generation + RUNNING`); failure to renew logs and the execution must not commit |
| Waiting duplicate | Polls every 0.25 s up to 75 s (`RUN_CLAIM_WAIT_SECONDS` > TTL) for terminal state or lease expiry, then takes over or acks |
| Release | On transient failure the owner backdates `claim_expires_at` (fenced) so the Celery retry takes over immediately at the next generation |
| Fencing | **Every** persist/finish/ledger path re-checks `claim_token + claim_generation` in its own transaction. A fenced-out execution acks `{"stale_claim": true}` and commits nothing; cancelled executions never mutate state (regression tests: `tests/unit/test_processing_task_lifecycle.py`) |
| Terminal | `SUCCEEDED`/`FAILED` set `finished_at`; deterministic provider-output failures mark run+document `FAILED` without Celery retry; transient failures propagate → Celery retry (3, backoff) → DLQ + terminal FAILED marking. `SUPERSEDED` is set on reprocess (prior run superseded, history retained). Partial-unique index guarantees ≤1 active (`QUEUED`/`RUNNING`) run per document |
| Timeouts | Provider call 60 s default < claim lease discipline < task soft limit 300 s (flow deadline at soft − 15 s) < hard limit 360 s (`apps/worker/celery_app.py`) |

The same token+generation+lease pattern fences integration message claims
(`integration_message_claims`, `integration_attachment_ingestions`;
migrations `0014`/`0015`) — see [DATA_MODEL.md](DATA_MODEL.md).

## 6. Other status vocabularies (no transition table in code)

CHECK-constrained only: approvals are rows, not a status machine
(`decision ∈ APPROVE/REJECT/RETURN`, `superseded_at` marks invalidation);
exports `PENDING → SUCCEEDED|FAILED`; outbox `PENDING → PROCESSING →
DONE|FAILED` (relay, max 5 attempts); checklist items
`NOT_REQUESTED/REQUESTED/RECEIVED/UNDER_REVIEW/ACCEPTED/REJECTED/WAIVED`
(patched via API, readiness computed from them); integration events
`RECEIVED → PROCESSING → COMPLETED|FAILED`.
