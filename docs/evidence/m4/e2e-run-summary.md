# M4 vertical-slice E2E evidence

Generated from a real Playwright run (e2e/review.spec.ts) against local
Postgres/Redis/RustFS with the deterministic stub extractor and a
synthetic invoice fixture. No live provider was involved.

- Document: `a3877455-3172-415b-a950-35617052ce36`
- Extraction: `9cc0b820-de40-4a4a-9138-7eadf309c1d2`
- Validation run: `b108d8c7-e155-4beb-a9a9-4cffbe9f4ad2`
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

- `export.downloaded` (USER, 2026-12-11T06:58:58.803455Z)
- `export.completed` (USER, 2026-12-11T06:58:58.703776Z)
- `export.downloaded` (USER, 2026-12-11T06:58:58.635117Z)
- `document.status_changed` (USER, 2026-12-11T06:58:58.555918Z)
- `export.completed` (USER, 2026-12-11T06:58:58.555918Z)
- `document.status_changed` (USER, 2026-12-11T06:58:58.406351Z)
- `document.approve` (USER, 2026-12-11T06:58:58.406351Z)
- `document.validation_completed` (USER, 2026-12-11T06:58:58.189890Z)
- `document.corrected` (USER, 2026-12-11T06:58:58.189890Z)
- `document.downloaded` (USER, 2026-12-11T06:58:57.995858Z)
- `document.validation_completed` (SYSTEM, 2026-12-11T06:58:56.807602Z)
- `document.status_changed` (SYSTEM, 2026-12-11T06:58:56.802483Z)
- `document.status_changed` (SYSTEM, 2026-12-11T06:58:56.795187Z)
- `document.status_changed` (SYSTEM, 2026-12-11T06:58:56.772680Z)
- `document.intake_started` (SYSTEM, 2026-12-11T06:58:56.717633Z)
- `document.uploaded` (USER, 2026-12-11T06:58:51.704584Z)

Export verification: CSV and JSON downloads were read back in the test
and asserted to contain the corrected invoice number and the approved
grand total; content hashes shown in the UI match the stored artifacts.
