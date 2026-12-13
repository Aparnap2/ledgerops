# LedgerOps — Autonomous M1 Execution Mandate

Saved 2026-12-10 from the founder's handoff brief. This is the operative
summary; the full brief text governs where this summary is silent.

## Operating instruction

Continue implementation autonomously. Do not stop for approval on ordinary
engineering decisions. Resolve from the spec (`LedgerOps_Product_Engineering_Specification.md`),
`IMPLEMENTATION_PLAN.md`, and existing code patterns. If documents conflict,
preserve security/data-integrity invariants and document the discrepancy in
the plan. Do not invent requirements or silently weaken existing ones.

Decision priorities: (1) tenant isolation/authorization, (2) data integrity,
(3) idempotency/recoverability, (4) security/privacy, (5) observability,
(6) simplicity, (7) performance only where justified. Never fabricate test
results or external-integration verification. Use local mocks/fixtures when
credentials/services are unavailable.

## Hard boundaries (stop conditions)

- Never modify `main`. Never merge PR #1 (draft until founder review).
- No force-push. No discarding uncommitted user work without inspection.
- Stop and report only if: a change would weaken tenant isolation/auth/audit,
  a destructive migration cannot be made safe, user work would be overwritten,
  a product decision cannot be resolved from the spec, or **Gate B is reached**
  (mandatory founder review — the agent never self-approves Gate B).
- No AI extraction/OCR/bookkeeping decisions before Gate B approval.

## M1 objective

Demonstrable path: **upload → private storage → DB record → transactional
outbox → queue → worker → processing status → audit event**, retry-safe with
no duplicate documents or inconsistent state. Email intake (T-1.9) must not
block this path; it is finished after the core path via the approved scope.

## T-1.9 approved scope (1A 2A 3A 4A) + refinement

1. Provider-neutral integration contract; real Gmail/M365 adapters deferred
   post-Gate B. Gmail Mockoon env + failure scenarios are Gate B evidence.
2. Tenant-owned mailbox **connection record is the tenant authority**;
   tenant identity is never taken from webhook payloads. The webhook must
   additionally be authenticated (per-connection secret) and its provider
   identity validated before accepting an event.
3. Gmail-only Mockoon for Gate B (watch/history/messages/attachments +
   Pub/Sub-style notifications + failure scenarios).
4. IMAP poller retained only as a disabled-by-default fallback behind the
   same intake contract; **no 60s beat, no polling-primary behaviour**.
   Reconciliation (history/cursor) is separate from polling.

Non-negotiables: notification-only webhooks (workers fetch content);
durable deduplicated receipts before ack; shared ingestion pipeline for all
providers; attachment path validated/sniffed/scanned like uploads.

## Cross-cutting invariants (unchanged from M0)

RLS + non-superuser `ledgerops_app`; transaction-scoped tenant context;
RBAC; append-only audit in the business transaction; idempotency keys;
httpOnly cookie auth; CORS/CSRF; Decimal strings for money; UTC timestamps.
Observability is extended, never forked: request/correlation/trace ids,
document + processing-run + task ids on every flow; never log document
contents, personal data, tokens, or credentials.

## Quality gates

Per task: focused tests → relevant suite → fix root causes (never skip/xfail
to go green) → update plan → commit at coherent milestones. At milestones:
`./scripts/gates.sh`, full backend tests, web unit tests, Playwright E2E,
migration check + up/down tests, RLS/cross-tenant security tests,
worker/outbox reliability tests. Mark tasks complete only on passing evidence.

## Git policy

Work on `feat/m0-foundation` only. Small logical commits at coherent
milestones. No secrets/local data committed. Push follows the existing
established workflow (feature branch only, verify remote SHA after);
PR #1 stays draft/unmerged.

## Gate B (mandatory stop)

Evidence required: successful upload→worker lifecycle, tenant isolation,
private storage, durable outbox, retry/DLQ behaviour, idempotent duplicates,
reprocessing, audit integrity, correlation/trace propagation, T-1.9 mock
evidence, all gates green. Then: full verification, diff inspection, plan
update, concise Gate B report with exact HEAD SHA — and **stop for founder
review**. Do not begin M2.

## Deferred explicitly

Real Gmail OAuth + push subscription lifecycle; Microsoft 365 adapter;
production OTLP collector/dashboards/alerting; production `/metrics`
ingress restriction; production object-storage credentials/deployment;
IMAP live-server verification.
