# LedgerOps — Pilot Guide (commercial)

_Status: 2026-12-14. Defines a single, narrow, paid pilot and how its
result is judged. Measurement mechanics live in
[PILOT_PLAN.md](PILOT_PLAN.md); extraction thresholds live in
[DOCUMENT_INTELLIGENCE_EVALUATION.md](DOCUMENT_INTELLIGENCE_EVALUATION.md);
product boundaries live in [PRODUCT_SCOPE.md](PRODUCT_SCOPE.md)._

## What a pilot is

One firm, one document population, one workflow, a measured before/after,
and a written decision. It is not a free trial of a broader roadmap and it
is not a proof of "AI invoice automation" in general.

## Offer template (fill per firm)

| Item | Definition |
|---|---|
| Firm | One accounting/bookkeeping firm (one tenant) |
| Document population | That firm's purchase invoices for an agreed set of clients — count and period agreed in writing before start |
| Users | At least 2 real users: one bookkeeping operator, one approver |
| Duration | Agreed window (proposal: 4 working weeks of live documents) |
| Scope | The six-step workflow in [PRODUCT_SCOPE.md](PRODUCT_SCOPE.md) §2, CSV/JSON export only |
| Baseline | Measured on the firm's current process **before** activation (§ below) |
| Success criteria | The three-part gate below, agreed before the pilot starts |
| Exit | Written decision: proceed / narrow scope / remediate / stop |
| Price | Founder decision; not defined in this repository |

## Sequence

1. **Baseline first.** Per document: handling start/end, follow-up time,
   rework time, exception count, completion outcome. Same document types
   and comparable periods as the pilot window. No baseline, no percentage
   reduction claim — see [ROI_MODEL.md](ROI_MODEL.md).
2. **Permissioned corpus.** Obtain a representative sample (scanned +
   born-digital, multiple suppliers, multiple layouts) with documented
   source, permission basis and redaction status. Intake through
   `scripts/intake_corpus.py`; preserve original hashes; freeze the
   manifest SHA-256. Separate `dev` (tuning) from `heldout` (evaluation)
   and keep suppliers from leaking across the split where corpus size
   permits.
3. **Independent ground truth.** Critical fields and evidence locations
   checked against the original documents by a second reviewer;
   disagreements adjudicated and recorded. Ambiguous or unreadable fields
   are recorded as such — never invented.
4. **Evaluate before claiming.** Run the held-out DIEF
   (`uv run python -m evals.dief.run --corpus <corpus-dir> --split heldout`)
   against the frozen
   thresholds. Preserve the complete report: failures, field-level
   results, document-level outcomes, intervals, corpus composition, cost
   including failed attempts.
5. **Pilot activation** only after corpus evaluation is recorded and the
   entry criteria in [PILOT_PLAN.md](PILOT_PLAN.md) hold.
6. **Measure and decide.** Freeze metric snapshots, review audit samples,
   record the customer's usability judgement, then write the decision.

## The decision gate

A pilot is judged on three independent axes — all three must be recorded,
none may be inferred from the others.

| Axis | Question | Pass condition |
|---|---|---|
| Workflow value | Did measured handling time fall, with no increase in material errors? | Agreed reduction met on measured (not estimated) minutes |
| Integrity | Were approvals, exports and tenant boundaries respected? | Zero unauthorised approvals/exports, zero cross-tenant successes, audit coverage verified by sampling |
| Extraction quality | Do the frozen thresholds hold on the held-out real corpus? | Thresholds in `docs/DOCUMENT_INTELLIGENCE_EVALUATION.md` met, with sample sizes and 95% intervals reported |

Decision rule:

- All three pass → propose a paid continuation with the same narrow scope.
- Workflow value passes, extraction quality fails → **narrow the supported
  document population** (a subset of suppliers/layouts) or remediate the
  specific failure classes; report the limitation openly.
- Integrity fails → stop; fix before any further pilot.
- Workflow value fails → the hypothesis is wrong for this firm; report it
  as failed and do not propose a larger contract.

## Never promised

- Extraction accuracy on document types outside the agreed population.
- Automatic posting to Tally/accounting software.
- That every invoice will be processed without human review.
- A timeline for capabilities listed as out of scope in
  [PRODUCT_SCOPE.md](PRODUCT_SCOPE.md) §4.

## Deliverable at the end of a pilot

One short written report: baseline vs pilot numbers with their source
queries/snapshots, the held-out evaluation report, failure classification
(parsing / OCR / layout / normalisation / extraction / validation), audit
sample results, and the decision with its reasons. Numbers without a
source are omitted, not estimated.
