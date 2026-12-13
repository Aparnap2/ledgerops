# M4 evidence trail

Captured from a real Playwright run (`apps/web/e2e/review.spec.ts`)
against the local stack (Postgres, Redis, RustFS, Celery worker + beat,
deterministic stub extractor, Tesseract OCR available). All data is
synthetic fixture data; no live provider was involved.

## Sequence

Upload → Storage → Queue → Intake → Classification → Extraction →
Validation → Correction → Revalidation → Human approval →
Approved snapshot → CSV export → JSON export → Audit verification.

## Screenshots

| File | Step |
|---|---|
| `01-upload-inbox.png` | Upload via inbox dialog; row appears RECEIVED |
| `02-review-fields.png` | Review workspace: extracted fields, confidence, evidence pages, validation results |
| `03-correction.png` | `invoice_number` corrected; history + appointment of effective value |
| `04-approval.png` | APPROVED state after human decision |
| `05-export.png` | Export section with download links and content hashes |

## Machine-readable evidence

- `audit-event-sequence.json` — the document's audit trail for the run
  (document / extraction / validation-run identifiers correlated).
- `e2e-run-summary.md` — run summary with identifiers and verified steps.

Logs are not committed raw: worker/API log lines contain synthetic IDs
only in this fixture run, and the audit JSON above is the durable,
sanitized record. No credentials, tokens, signed URLs, or real tenant
data appear in any artifact.
