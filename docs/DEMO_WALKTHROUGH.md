# LedgerOps demo walkthrough (synthetic)

A complete, offline, deterministic run of the purchase-invoice workflow:
intake → extraction → deterministic validation → human review → approval →
export → audit trail. Everything is synthetic; no paid API, no customer
document, no real credential.

## Start

```bash
scripts/demo.sh up      # infra + migrations + demo firm + 5 invoices + web
```

First run takes a couple of minutes (Postgres start, migrations, web build).
It prints the URLs; sign in with:

| | |
|---|---|
| Email | `owner@demo-firm.example` |
| Password | Random per demo instance: printed by `scripts/demo.sh up`; persisted in `.demo/demo-password` (mode 0600). Override with `DEMO_OWNER_PASSWORD` (sign-in) or `DEMO_PG_PASSWORD` (Postgres) before a fresh `up`. |

```bash
scripts/demo.sh status   # what is running
scripts/demo.sh down     # stop processes/containers, keep data
scripts/demo.sh reset    # delete demo volumes + local state, then re-run `up`
```

`reset` wipes `.demo/`, so the next `up` generates a fresh random demo
password (stored in `.demo/demo-password`, mode 0600).

The demo uses its own compose project (`ledgerops-demo`), ports
(Postgres 5444, Redis 6391, API 8010, web 3010) and volumes, so it can run
beside the dev stack without touching it. State lives in `.demo/`
(git-ignored).

## What was seeded

Five synthetic invoices (`demo/documents/*.pdf`) whose stub-extractor
fixtures are committed in `demo/fixtures/extraction.json`, keyed by content
SHA-256. Verified end state after seeding (this is what the app shows):

| Document | Status | Issues | What it demonstrates |
|---|---|---|---|
| `clean-purchase-invoice.pdf` | `VALIDATING` | none | happy path: extraction + validation pass, document is approvable |
| `duplicate-original-invoice.pdf` | `VALIDATING` | none | the "original" half of the duplicate pair |
| `duplicate-resubmitted-invoice.pdf` | `REVIEW_REQUIRED` | `VAL-009` | the same supplier invoice number arrives twice → human decides |
| `missing-total-invoice.pdf` | `REVIEW_REQUIRED` | `VAL-001` | required field missing |
| `total-mismatch-invoice.pdf` | `REVIEW_REQUIRED` | `VAL-008` | tax + taxable do not reconcile with the declared total |

`VALIDATING` with zero issues means "processed and valid, awaiting a human
approval" — approval is a human action and there is no automatic path.

## The walkthrough

1. **Intake** — open *Documents*. Each row shows the source file, status,
   client, document type, received time, size and truncated SHA-256.
2. **Validation output** — open the missing-total invoice. The review screen
   shows the source document beside the extracted fields, page-level
   evidence per field, and the `VAL-001` issue naming the missing field.
3. **Correction** — correct the field with a note. The correction is
   audited; the document re-validates.
4. **Duplicate candidate** — open the resubmitted Sunrise invoice. `VAL-009`
   flags it against the original. Neither copy is auto-deleted or
   auto-merged; a human chooses.
5. **Approval** — approve the clean invoice. Approval writes an immutable
   snapshot and an audit event; no approval exists without a named human.
6. **Export** — export approved invoices as CSV/JSON from the document
   review workspace; the export itself is audited.
7. **Audit trail** — open *Audit*. Every state change, correction, approval
   and export is present with actor, timestamp and correlation id.

## What this demo does *not* prove

- It says nothing about extraction accuracy: the extractor here is the
  deterministic stub reading committed fixtures. Real-document accuracy is
  measured separately by the held-out evaluation
  ([DOCUMENT_INTELLIGENCE_EVALUATION.md](DOCUMENT_INTELLIGENCE_EVALUATION.md)).
- It is not a deployment: local processes, local storage backend, no TLS,
  no real secrets.
- It implements the narrow workflow in [PRODUCT_SCOPE.md](PRODUCT_SCOPE.md),
  not a general accounting platform.

## Captured screenshots

Real screenshots of the running demo (not mockups) are committed under
[`docs/screenshots/`](screenshots/):

- `demo-documents.png` — the documents list with the five synthetic invoices.
- `demo-invoice-review.png` — the missing-total invoice review screen,
  with extracted fields, evidence and the `VAL-001` issue.
- `demo-exceptions.png` — the exceptions list (`VAL-001`, `VAL-008`,
  `VAL-009`).
- `demo-audit.png` — the audit trail of the demo tenant.

## Notes

- Every re-run of the seed replays the same uploads (stable idempotency
  keys), so `scripts/demo.sh seed` does not create duplicates.
- Test the assets themselves with
  `uv run pytest tests/unit/test_demo_assets.py` — it pins the payload
  hashes, fixture keys and the defect each scenario is supposed to carry.
