# M4 vertical-slice E2E evidence

Generated from a real Playwright run (e2e/review.spec.ts) against local
Postgres/Redis/RustFS with the deterministic stub extractor and a
synthetic invoice fixture. No live provider was involved.

- Document: `704049c9-ca3b-4310-9eb2-e4545be1b646`
- Extraction: `3767466c-04b8-43db-bf05-23ca7f92d25f`
- Validation run: `5594b660-d2de-4a8b-842e-405aba359bba`
- Flow: upload -> intake -> classify -> extract -> validate ->
  correction (invoice_number) -> revalidation -> approval ->
  CSV export -> JSON export -> audit verification

## Artifacts

- `01-upload-inbox.png` — inbox after UI upload, row RECEIVED
- `02-review-fields.png` — review workspace with evidenced fields
- `03-correction.png` — corrected invoice_number with history
- `04-approval.png` — APPROVED state with snapshot hash
- `05-export.png` — export section with download + sha256
- `audit-event-sequence.json` — document audit trail for the run

## Audit actions observed

- `export.downloaded` (USER, 2026-12-11T07:14:03.751890Z)
- `export.completed` (USER, 2026-12-11T07:14:03.651258Z)
- `export.downloaded` (USER, 2026-12-11T07:14:03.582537Z)
- `document.status_changed` (USER, 2026-12-11T07:14:03.490696Z)
- `export.completed` (USER, 2026-12-11T07:14:03.490696Z)
- `document.approve` (USER, 2026-12-11T07:14:03.306837Z)
- `document.status_changed` (USER, 2026-12-11T07:14:03.306837Z)
- `document.validation_completed` (USER, 2026-12-11T07:14:03.057520Z)
- `document.corrected` (USER, 2026-12-11T07:14:03.057520Z)
- `document.downloaded` (USER, 2026-12-11T07:14:02.819949Z)
- `document.validation_completed` (SYSTEM, 2026-12-11T07:14:01.184738Z)
- `document.status_changed` (SYSTEM, 2026-12-11T07:14:01.179154Z)
- `document.status_changed` (SYSTEM, 2026-12-11T07:14:01.171993Z)
- `document.status_changed` (SYSTEM, 2026-12-11T07:14:01.163369Z)
- `document.intake_started` (SYSTEM, 2026-12-11T07:14:01.123594Z)
- `document.uploaded` (USER, 2026-12-11T07:13:58.535558Z)

Export verification: CSV and JSON downloads were read back in the test
and asserted to contain the corrected invoice number and the approved
grand total; content hashes shown in the UI match the stored artifacts.
