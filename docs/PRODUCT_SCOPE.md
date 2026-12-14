# LedgerOps — Product Scope (frozen)

_Status: FROZEN 2026-12-14. This document is the authority on **what the
product is and is not**. Engineering is at `v0.1.0-engineering-foundation`
(`83fc3aa`). Platform feature development is closed; the only additions
allowed are those required to run a pilot or to fix defects found by
evidence._

Related: [PILOT_GUIDE.md](PILOT_GUIDE.md) (the commercial pilot),
[PILOT_PLAN.md](PILOT_PLAN.md) (measurement discipline),
[DOCUMENT_INTELLIGENCE_EVALUATION.md](DOCUMENT_INTELLIGENCE_EVALUATION.md)
(frozen evaluation thresholds), [DATA_INTEGRITY_ARCHITECTURE.md](DATA_INTEGRITY_ARCHITECTURE.md).

## 1. Beachhead hypothesis (to be validated, not asserted)

**Niche:** small and mid-sized accounting and bookkeeping firms in India
that process purchase invoices for multiple business clients, where staff
manually collect, review, correct and enter invoice data into Tally or
spreadsheets.

| Role | Definition |
|---|---|
| Economic buyer | Firm owner, managing partner or operations manager |
| Daily users | Accountants and bookkeeping staff |
| Pain | Repetitive invoice entry, inconsistent documents, GST-field errors, duplicate invoices, manual follow-ups, review overhead |
| Product promise | Reduce manual purchase-invoice processing and improve control over exceptions, evidence and approvals |

Why this niche: the workflow repeats across many clients; there is an
existing human process to replace; the buyer is identifiable; the workflow
can be demonstrated without building an accounting platform; the current
architecture already addresses most of it.

**This is a hypothesis.** The commercial validation target (30 firms
researched, 10 qualified conversations, 5 workflow observations, 2 design
partners, 1 paid pilot) exists to falsify it. A narrower or different
segment is an acceptable outcome if the evidence points there.

## 2. The one workflow

```text
purchase invoice received
   -> intake (upload, provenance, tenant, idempotency)
   -> processing (parse/OCR, extraction with evidence references)
   -> deterministic validation (required fields, GST checks, totals,
      duplicate candidates, configurable exceptions)
   -> human review (source document beside extracted fields + evidence
      + issues, corrections)
   -> approval (authorised human, immutable snapshot, audit trail)
   -> export (agreed CSV/JSON for the firm's existing workflow)
```

Every step above exists in this repository and is exercised by tests. The
product is this loop, operated by a human, for one firm's purchase-invoice
population.

## 3. Supported document population (deliberately narrow)

In scope for a pilot:

- Purchase invoices (supplier → buyer), born-digital PDF and scanned
  image/PDF, single- or multi-page.
- The GST-style field model already implemented: supplier name, supplier
  GSTIN, invoice number, invoice date, taxable value, CGST, SGST, grand
  total, line items.
- English-language documents. Other languages are unsupported until a
  held-out evaluation proves otherwise.

Out of the supported population (must be refused, flagged or handled as an
exception — never silently "extracted"):

- Handwritten invoices and photographed crumpled documents.
- Non-invoices (statements, purchase orders, delivery challans).
- Credit notes and revised invoices — detected as duplicate/conflict
  signals, never auto-resolved.
- Any document type not listed above.

A narrower supported population with a reliable exception path is the
commercial position. Broad, unverified extraction is not.

## 4. Explicitly out of scope (do not build)

Autonomous accounting agents · automatic journal posting · full Tally
synchronisation · bank reconciliation · sales invoice processing · GST
return filing · WhatsApp automation · multiple OCR engines as
user-selectable features · generic workflow builders · per-customer custom
dashboards.

(Tesseract remains the default OCR engine and LiteParse remains an
opt-in adapter for internal evaluation only — this is not an OCR-engine
feature for buyers.)

## 5. Definition of production-grade

Production-grade means *the supported workflow can be trusted under real
operating conditions* — not feature completeness.

| Requirement | State | Evidence |
|---|---|---|
| Multi-tenancy | Implemented; tenant isolation via fail-closed RLS on `app.tenant_id` | `migrations/`, `tests/security/` |
| Security | Authentication, RBAC matrix, private object storage, per-IP login rate limit | `docs/RBAC_MATRIX.md`, `docs/SECURITY.md` |
| Reliability | Idempotency keys, outbox relay, fenced run claims, bounded retries, DLQ | `docs/ARCHITECTURE.md`, chaos suites |
| Auditability | Append-only audit trail with grant + trigger immutability | `docs/STATE_MACHINES.md`, audit tests |
| Data integrity | Immutable source document and approval snapshots; sha-verified lineage | `docs/DATA_INTEGRITY_ARCHITECTURE.md` |
| Human control | Mandatory approval; no automated approval path exists | workflow + RBAC tests |
| Recovery | Backup/restore drill with checksum verification, run in CI | `scripts/backup_restore_drill.sh`, CI `Backup drill (compose)` |
| Observability | Metrics/tracing, token-gated metrics endpoint, Prometheus rules validated; **not yet verified on live targets** | `docs/OBSERVABILITY.md` |
| Extraction quality | **Unproven on real documents** — thresholds frozen, corpus pending | `docs/DOCUMENT_INTELLIGENCE_EVALUATION.md` |
| Deployment | Reproducible images and workflow exist; **no environment is configured yet** (deploy secrets unset) | `docs/DEPLOYMENT_CI.md` |
| Operations | Runbook with failure procedures and drills | `docs/RUNBOOK.md` |

Three rows are open. Until they close, LedgerOps is **not advertised as
production-ready**.

## 6. Claims discipline

Allowed today:

- "Runs locally with no paid APIs."
- "Extracts purchase-invoice fields with page-level evidence and
  deterministic validation on the supported document population."
- "Every approval and export is human-made and audited."
- "Synthetic evaluation and the stub provider prove the plumbing, not
  extraction accuracy."

Not allowed until evidence exists:

- Any accuracy, precision or recall number on real invoices.
- "Production-ready", "enterprise-grade", "Tally integration".
- Any claim that the system processes all invoice types.

## 7. Change control

Widening the scope (new document types, a second workflow, an accounting
integration) requires an evidence-driven reason — a pilot failure class or
a design partner's measured need — recorded in
`IMPLEMENTATION_PLAN.md`. Feature ideas that are not pilot-driven are
declined by default.
