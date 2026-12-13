# LedgerOps Pilot Plan

_Purpose: the pilot's scope, entry/exit criteria, and measurement
discipline — so a pilot result is evidence, not marketing. Criteria are
spec §14.4 (`LedgerOps_Product_Engineering_Specification.md`); ROI
formulas are in [ROI_MODEL.md](ROI_MODEL.md); quality thresholds in spec
§12.6 are summarised in [AI_EVALUATION.md](AI_EVALUATION.md). No pilot has
run yet at `5e740ea` — this plan defines readiness, it does not report results._

## Scope (spec §14.4 proposed acceptance framework)

| Dimension | Pilot minimum |
|---|---|
| Documents | ≥100 representative documents processed through intake→validation→review |
| Clients | ≥2 client organisations (tenant-scoped; routing between them exercised) |
| Users | ≥2 real workflow users (e.g. one bookkeeper + one approver role) |
| Time | ≥30% reduction in **measured** manual handling time for the scoped process vs the §14.1 baseline |
| Errors | no increase in material processing errors vs baseline |
| Safety | **zero** unauthorized approvals and **zero** unauthorized exports |
| Audit | all critical transitions auditable (approval, correction, export, status changes carry audit rows) |
| Usability | customer agrees the new SOP is operationally usable |

Scoped process for the first pilot: purchase-invoice intake for the
participating clients (the implemented vertical slice). CSV/JSON export
only — no accounting-system sync, filing, payments, or WhatsApp
(deferred per spec §18 / `IMPLEMENTATION_PLAN.md`).

## Prerequisite: baseline before activation (spec §14.1)

Measure the existing process first, per document: handling start/end,
follow-up time, rework time, exception count, final completion. Match
document types and comparable periods — do not compare an easy week
against a hard one. These baseline minutes/volume feed `RoiInputs`
directly (see [ROI_MODEL.md](ROI_MODEL.md)); without a baseline there is
no `% reduction` claim to make.

## Prerequisite: a real gold corpus (Workstream D)

Pilot extraction quality must be measured on a representative corpus
(real scans, multi-page, tables, poor quality, rotated pages) with
hand-authored expected values, run through the provider protocol path —
see [AI_EVALUATION.md](AI_EVALUATION.md). The synthetic `gold-v1` set
measures stub plumbing only and **must not** be quoted as pilot accuracy.
Proposed release thresholds to measure against (spec §12.6): ≥99%
supported-file ingestion, ≥95% required-field exact match, ≥98%
critical monetary-field exact match, ≥99% routing precision, ≥95%
duplicate precision, 100% critical-transition audit coverage,
0 unauthorized cross-tenant successes, 0 unapproved exports.

## Entry criteria (all must hold before pilot data counts)

1. Gates green locally (`scripts/gates.sh`) and integration/security/
   chaos/e2e suites passing (CI: see PR checks — never claimed by fiat; see [TEST_PLAN.md](TEST_PLAN.md)).
2. Backup/restore drill passed within the current change window
   (`scripts/backup_restore_drill.sh`, [RUNBOOK.md](RUNBOOK.md) §5 cadence).
3. Baseline (§14.1) recorded for the pilot clients/process.
4. Provider mode decided and recorded: stub (deterministic, no real
   extraction quality) vs OpenRouter pinned model with egress/keys per
   [SECURITY.md](SECURITY.md). If stub, the pilot measures workflow/
   handling-time only and says so.
5. Kill switch rehearsed (`PROCESSING_PAUSED` — runs stay QUEUED, no
   data loss; [RUNBOOK.md](RUNBOOK.md) §4) and DLQ/reprocess path known.
6. Pilot tenant provisioned via owner CLI; users/memberships created;
   no production financial records in dev environments.

## Exit criteria

- All §14.4 scope minima met with measured (not estimated) numbers:
  document/client/user counts from the system, handling time from
  baseline-vs-pilot timings, error comparison on material errors.
- Zero unauthorized approvals/exports and zero cross-tenant successes
  in pilot audit review; audit coverage of critical transitions verified
  by sampling `audit_events` (permission-gated search endpoint).
- Metric snapshot(s) frozen for the pilot period
  (`POST /api/metrics/snapshots`, REPEATABLE READ — see [ROI_MODEL.md](ROI_MODEL.md))
  so the comparison is reproducible after the fact.
- Customer usability judgement recorded (SOP usable or not, with notes).
- If the ROI/time target is missed: investigate why (extraction quality?
  exception volume? workflow friction?) **before** proposing a larger
  contract (spec §14.4 closing rule). A failed pilot is reported as failed.

## Measured-vs-claimed discipline

- Report capacity (hours released) and cash (avoided rework/overtime
  minus recurring cost) as separate figures, always — hours are not cash
  ([ROI_MODEL.md](ROI_MODEL.md)).
- Provider `provider_calls` are best-effort telemetry, not billing;
  pilot cost-per-document must state its source and missing-cost rate.
- Model confidence is advisory; pilot quality numbers come from the gold
  corpus comparison, not confidence averages.
- Any number without a source query/snapshot/table is omitted from the
  pilot report, not estimated.
