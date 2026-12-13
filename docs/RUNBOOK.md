# LedgerOps Runbook (T-6.5)

_Operational procedures for backup, restore, rollback and common
incidents. Pair with `docs/DEPLOYMENT_CI.md` (deploy/CI) and
`docs/DATA_INTEGRITY_ARCHITECTURE.md` (invariants these procedures
protect)._

## 1. Backup

`scripts/backup_restore_drill.sh <backup_dir>` produces, in one run:

- `db.dump` — `pg_dump -Fc` of the source database + SHA-256 manifest.
- `files.tar.gz` — local storage tree (`.data/storage` by default; in
  staging this is the object-store volume — back the volume up by the
  same tarball method or replicate the bucket) + listing.
- `storage.sha256` — per-file SHA-256 manifest (paths relative to the
  storage root), the verification artifact for cross-cluster restores.

Scheduling (production/staging): run nightly off-peak, ship both
artifacts off-host, retain ≥14 daily + ≥4 weekly. The dump is taken
with a consistent snapshot by `pg_dump` itself; no application quiesce
is required for the database. Storage files are content-addressed, so a
file written after the tarball starts is harmless (orphans are inert;
missing files are not — see restore verification).

Env overrides: `BACKUP_SOURCE_DB`, `BACKUP_DRILL_DB`, `STORAGE_DIR`,
`SKIP_DROP=1` (keep drill DB for debugging).

## 2. Restore

### 2.1 Same-cluster restore (drill-verified)

```bash
./scripts/backup_restore_drill.sh /path/to/backup-dir   # includes restore+verify
```

The drill restores into a fresh database, diffs row counts for 36 core
tables against the source, compares the document `(id, sha256)` MD5
aggregate, and byte-compares every storage file. It exits nonzero on
any mismatch and drops the drill database afterwards. **A backup that
has never passed this drill is not a backup.** Run it after every
backup-tooling or schema change, and at least monthly in production.

Verified 2026-12-12 (twice, incl. after the Gate D2 hardening): PASS
against `ledgerops` (91 storage files byte-identical to the per-file
manifest, 36-table row-count diff empty) and against `ledgerops_test`
(2 documents/extractions; the document `(id, sha256)` MD5 aggregate —
an MD5 digest over concatenated id+sha256 pairs, not a SHA-256
aggregate — matched).

### 2.2 Cross-cluster / disaster restore

Roles are cluster-global and are **not** in the dump:

1. Provision a fresh Postgres 17 cluster; start only Postgres.
2. `uv run python -m scripts.bootstrap_roles` (creates/activates
   `ledgerops_owner` DDL role and NOLOGIN `ledgerops_app`; see
   `scripts/bootstrap_roles.py`).
3. Verify both archive checksums BEFORE using either artifact
   (the drill script does this automatically; by hand:
   `(cd <backup-dir> && sha256sum -c db.dump.sha256)` and
   `(cd <backup-dir> && sha256sum -c files.tar.gz.sha256)` — any
   mismatch means the backup media are corrupt; do not proceed).
4. `createdb`, then `pg_restore --no-owner --no-privileges` as in the
   drill script.
5. Restore storage files into the storage root; verify per-file
   SHA-256 against the manifest from inside the restored storage root:
   `(cd <storage-root> && sha256sum -c <backup-dir>/storage.sha256)`
   must pass with no FAILED lines, and the extracted file list must
   equal the manifest path list (the drill diffs both).
6. `uv run alembic current` must equal the dump's migration head;
   `uv run alembic check` must be clean before serving traffic.
7. Start Redis (queues/DLQ state is reconstructible: outbox relay +
   reprocess; in-flight Celery jobs are lost and their runs expire via
   claim leases — §4), API, beat (exactly one), worker.
8. Smoke: `/health`, `/ready`, login, upload a document end-to-end,
   confirm extraction + audit row.

### 2.3 Point-in-time / partial restore

`pg_restore -t <table>` restores single tables into a scratch database
for inspection. Never restore a single financial table (extractions,
approvals, audit) into a live database without a full-database plan —
referential and lineage invariants span tables
(`docs/DATA_INTEGRITY_ARCHITECTURE.md` §2).

## 3. Migration rollback

Migrations are transactional and checksummed in
`bench.schema_migrations`-style bookkeeping (`alembic_version` +
constraints in-file). Rollback procedure:

1. Stop worker/beat (API can stay read-only during installs).
2. `uv run alembic downgrade <previous>` — each migration in this repo
   ships a tested downgrade; verify with `alembic check` after.
3. Restart services; watch DLQ depth and error rates (§4).
4. If downgrade fails midway: restore from the pre-deploy backup
   (§2.2) instead of hand-editing schema. Never edit an applied
   migration file; ship a forward fix migration.

## 4. Incident quick reference

| Symptom | First checks | Action |
|---|---|---|
| Processing appears stalled | `ledgerops_processing_runs_queued/running` gauges on `/metrics`; worker logs | If provider-wide outage: enable kill switch (`PROCESSING_PAUSED=true`, worker restart or settings reload per deploy model) — runs stay QUEUED and resume on redelivery. Do not delete runs. |
| DLQ depth growing | `/metrics` `ledgerops_dlq_depth`; `dead_letter_tasks` rows by `exception_type` | Permanent errors (config/output) are terminal by design — fix config/model, then reprocess documents. Transient exhaustion already marked run+document FAILED; reprocess after provider recovery. |
| A run stuck RUNNING | Claim lease: `claim_expires_at` on `processing_runs` | Wait for lease expiry (≤60s after heartbeat death) or worker death; takeover is generation-CAS — do not hand-update status. |
| Provider returning 401/403 | `provider_calls.error_type`, worker logs | Fix `OPENROUTER_API_KEY`/`MODEL_NAME`; no data loss — affected docs are FAILED (permanent) or queued. |
| Suspected tenant-isolation breach | Audit search by actor/resource; RLS is the backstop | Preserve `audit_events` (append-only); rotate affected credentials; session revocation is per-request DB-checked. |
| Storage (RustFS/S3) down | Upload 5xx; storage healthcheck | Intake fails closed before DB commit (no orphan rows by design); restore storage, retry uploads (same idempotency key) safely. |
| Kill switch left on | `PROCESSING_PAUSED` in env | Unset/false + restart workers. Check `{"paused": true}` task results in logs. |

## 5. Drill cadence and evidence

- Monthly: full drill (§2.1) on production backups; file the PASS
  output (counts diff empty, document md5, storage byte-compare) with
  the change record.
- After any migration: drill at least once against a database that has
  passed through the new migration.
- Object storage: quarterly bucket-level restore test into a scratch
  bucket (same manifest method).
