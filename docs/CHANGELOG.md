# LedgerOps Changelog

_Purpose: the milestone record from M0 to the D1 checkpoint, with commit
SHAs so any claim can be inspected in git. Task-level detail, gates and
acceptance criteria live in `IMPLEMENTATION_PLAN.md` (source of truth,
not edited by this pack); SHAs below are taken from it and cross-checked
against `git log` at `5e740ea`. Dates are commit/approval dates recorded
in the plan._

## Unreleased

- **T-6.5:** verified backup/restore drill (`scripts/backup_restore_drill.sh`)
  + runbook (`docs/RUNBOOK.md`) — drill PASS twice 2026-12-12 (dev DB:
  91 storage files byte-identical, 36-table row-count diff empty; test DB:
  document aggregate md5 matched). Committed as `67f4803`.
- **T-6.6 (this pack):** documentation pack + ADRs
  (`docs/ARCHITECTURE.md` … `docs/DECISIONS.md`), written against code at
  `5e740ea`–`67f4803`, migration head `0028`.
- **Gate D1 APPROVED** by founder (2026-12-12, at `9ddba5a`); D1 follow-up
  snapshot REPEATABLE READ consistency landed (`5e740ea`) with an
  interleaved-writer concurrency test.
- CI/deploy templates (T-6.4): **GitHub Actions green on PR head
  `67f4803`** (typecheck/lint/unit/web-unit/integration+security/e2e all
  pass; deploy template skipped by design on non-main). First run had
  failed on missing OCR binaries in the runner — fixed in `f128555`.
- Remaining: Gate D2 (pilot-ready) after this pack; Workstream D gold-set
  expansion (blocked on real source documents — do not fabricate).

## M5/M6 → Gate D1 checkpoint

| Task | Commit | Summary |
|---|---|---|
| T-5.1 dashboard summary API | `d98b0e8` | tenant-scoped aggregates: status/severity counts, overdue tasks, checklist readiness, processing avg/p95 |
| T-5.3 audit search API | `debe191` | permission-gated (`VIEW_AUDIT_LOG`), cursor-paginated audit listing |
| T-5.2 ROI + metric snapshots (0028) | `e03aebe` | pure Decimal ROI formulas; snapshot persistence (REPEATABLE READ consistency added in `5e740ea`) |
| T-6.1 security suite | `a591c0f` | all 12 spec §12.4 cases automated; found+fixed revoked-session bug |
| T-6.2 chaos suite | `3c3fe1c` | §12.3 failure-path invariants over API/pipeline/provider |
| T-5.4 reporting UI | `db8128b` | dashboard, reports/ROI, audit log pages |
| T-6.3 observability + kill switch | `a51aaa1` | OTel spans API→worker→provider, DLQ/queue gauges, `PROCESSING_PAUSED` kill switch |
| T-6.4 CI/CD templates | `0ece0e9` | GitHub Actions pipelines, Dockerfiles, staging compose (templates, locally validated) |
| Data-integrity standard | `9ddba5a` | `docs/DATA_INTEGRITY_ARCHITECTURE.md` + D1 checkpoint records |
| CI OCR provisioning fix | `f128555` | OCR binaries in integration/e2e runners and worker image |
| Snapshot consistency fix | `5e740ea` | metric snapshots read under REPEATABLE READ (D1 follow-up) |

## Gate V (vertical slice + real provider)

| Milestone | Commit | Summary |
|---|---|---|
| M4 vertical slice approved | `7c679b4` | T-4.1…T-4.5 complete (approval at `7c679b4`); slice commits: review bundle `039a30e` (plan records `d778dcc`), corrections `be16c44`, approvals `620278d`, exports `324d603`, review UI `73e07b5` |
| T-2.5 OpenRouter adapter | `489c8ca`, `0dc312d` | provider adapter + factory behind `DocumentExtractor`; stub remains default |
| Gate V remediation rounds | `21824ac`, `aae2403`, `7a6cf80` | failure taxonomy + provider-call ledger + egress guards; fenced run claims; async thread/timeout coordination |
| **Gate V APPROVED** | `6a62d81` | founder approval 2026-12-11 (cancelled executions never mutate state); ledger = best-effort telemetry, gold-v1 = synthetic plumbing only; PR #1 draft/unmerged — approval is not merge authorization |

## M3 — validation, duplicates, exceptions (IC-2 APPROVED at `6074c65`)

T-3.1 rules engine `7ed1378` · T-3.3 duplicate scoring `623effa` ·
T-3.2 VAL-001…010 `decb03a` · T-3.4 exception lifecycle + runner `05dec61` ·
T-3.5 exception/task API `21bc5bb` · T-3.6 exceptions UI `9dbc212` ·
IC-2 remediations (assigned-only auth, read visibility) `95d2768`,
`6074c65`.

## M2 — AI processing (founder checkpoint APPROVED at `0dd9c6c`)

T-2.1 extraction contracts `b369fcd` · T-2.2 document state machine
`4d64cc6` · T-2.3 provider protocols + stub `cbdbaf6` · T-2.4 OCR adapter
`844311f` · T-2.7 classification handling `26edc0f` · T-2.6 eval harness
`db281bb` · retry-guard remediation `0dd9c6c`.

## M1 — document infrastructure (Gate B APPROVED 2026-12-11)

T-1.1 storage `272b7a4` · T-1.2 documents schema (0009) `d92a0eb` ·
T-1.4 queue/DLQ (0010) `5b275cc` · T-1.5 outbox (0011) `15671d7` ·
T-1.3 secure upload `b579782` · T-1.6 safe reprocess (0012) `e14d44c` ·
T-1.7 inbox API `8687edf` · T-1.8 inbox UI `0a202e3` · T-1.9 integration
contract + Mockoon Gmail `d5140d9`, Gate B remediations `7362c9d`,
`b5fe833`, `fb266b7`, `e22edc9` (message/attachment claim fencing).

## M0 — foundation (Gate A APPROVED 2026-12-10, evidence `f350fab`)

T-0.1 scaffold `5291e6e` · T-0.2 config/logging/errors `71edb50` ·
T-0.3 DB core + migration 0001 `5e65a8d` · T-0.4 RLS + app role (0002)
`db1dcbe` · T-0.5 auth core `78c9339` · T-0.6 RBAC `b8fb1e4` · T-0.7 audit
writer `4399bb0` · T-0.8 idempotency `ecf17d0` · T-0.9 clients/memberships
`831ff91` (+ tenant-preserved-across-refresh `b11b82a`, client search
`830d3e7`) · T-0.10 web shell `4288dc8` · T-0.11 observability `bbc80a7` ·
production-config hardening `4098303`.

## Later M4 items recorded after Gate V

T-4.6 checklists (0026) `8877f02` · T-4.7 follow-ups (0027) `46d5d57` ·
metrics schema freeze (0028) `9054bdb` · T-4.8 checklist/follow-up UI
`f13a030`.

_Shas are short (7-char) as recorded in the plan/git log. Where the plan
and git log naming differ (T-4.1), both are shown above rather than
silently choosing one._
