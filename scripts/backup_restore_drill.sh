#!/usr/bin/env bash
# LedgerOps backup + restore drill (T-6.5).
#
# Produces a timestamped backup (pg_dump custom format + local storage
# tarball + SHA-256 manifest), restores it into a FRESH database on the
# same cluster, and verifies integrity: per-table row counts for core
# tables, document hash agreement, and byte-for-byte storage files.
# The drill database is dropped afterwards. Exit code is nonzero on any
# mismatch -- a backup that has never been restored is not a backup.
#
# Usage:
#   ./scripts/backup_restore_drill.sh [backup_dir]
# Env overrides:
#   BACKUP_SOURCE_DB   (default: ledgerops)
#   BACKUP_DRILL_DB    (default: ledgerops_restore_drill)
#   STORAGE_DIR        (default: .data/storage)
#   SKIP_DROP=1        keep the drill database afterwards (debugging)
#
# Cross-cluster restores additionally need roles provisioned first
# (scripts/bootstrap_roles.py) -- see docs/RUNBOOK.md.
set -euo pipefail

SRC_DB="${BACKUP_SOURCE_DB:-ledgerops}"
DRILL_DB="${BACKUP_DRILL_DB:-ledgerops_restore_drill}"
STORAGE_DIR="${STORAGE_DIR:-.data/storage}"
TS="$(date +%Y%m%d%H%M%S)"
BACKUP_DIR="${1:-/tmp/opencode/ledgerops-backups/$TS}"
mkdir -p "$BACKUP_DIR"

PG="docker compose exec -T postgres"
PSQL_OWNER=(-U ledgerops_owner)

echo "== backup: database $SRC_DB -> $BACKUP_DIR/db.dump"
$PG pg_dump "${PSQL_OWNER[@]}" -Fc -d "$SRC_DB" > "$BACKUP_DIR/db.dump"
(cd "$BACKUP_DIR" && sha256sum db.dump > db.dump.sha256)

echo "== backup: storage $STORAGE_DIR -> files.tar.gz"
if [ -d "$STORAGE_DIR" ]; then
  tar -czf "$BACKUP_DIR/files.tar.gz" -C "$STORAGE_DIR" .
  tar -tzf "$BACKUP_DIR/files.tar.gz" | grep -v '/$' | sort > "$BACKUP_DIR/files.listing" || true
else
  echo "  (no storage dir; empty archive manifest)"
  : > "$BACKUP_DIR/files.listing"
  tar -czf "$BACKUP_DIR/files.tar.gz" --files-from /dev/null
fi
(cd "$BACKUP_DIR" && sha256sum files.tar.gz > files.tar.gz.sha256)

TABLES="tenants users memberships auth_sessions auth_refresh_tokens clients accounting_periods documents document_versions processing_runs classifications extractions document_corrections validation_runs exceptions approvals exports audit_events tasks checklist_templates checklist_template_items client_checklists checklist_items checklist_evidence follow_ups follow_up_events metric_snapshots provider_calls dead_letter_tasks outbox_events processed_events idempotency_keys integration_connections integration_events integration_message_claims integration_attachment_ingestions"
counts() {
  local db="$1"
  for t in $TABLES; do
    $PG psql "${PSQL_OWNER[@]}" -d "$db" -Atc "SELECT '$t', count(*) FROM $t" 2>/dev/null || echo "$t MISSING"
  done
}
echo "== counts: source"
counts "$SRC_DB" > "$BACKUP_DIR/counts.source.txt"

cleanup() {
  if [ "${SKIP_DROP:-0}" != "1" ]; then
    $PG dropdb "${PSQL_OWNER[@]}" --if-exists "$DRILL_DB" || true
  fi
}
trap cleanup EXIT

echo "== restore: fresh database $DRILL_DB"
$PG dropdb "${PSQL_OWNER[@]}" --if-exists "$DRILL_DB"
$PG createdb "${PSQL_OWNER[@]}" "$DRILL_DB"
$PG pg_restore "${PSQL_OWNER[@]}" --no-owner --no-privileges -d "$DRILL_DB" < "$BACKUP_DIR/db.dump"

echo "== verify: row counts"
counts "$DRILL_DB" > "$BACKUP_DIR/counts.drill.txt"
if ! diff -u "$BACKUP_DIR/counts.source.txt" "$BACKUP_DIR/counts.drill.txt"; then
  echo "FAIL: row-count mismatch (see diff above)" >&2
  exit 1
fi

echo "== verify: document hash agreement (source vs restored)"
q="SELECT count(*) FROM documents WHERE tenant_id IS NOT NULL AND sha256 IS NULL"
src_null="$($PG psql "${PSQL_OWNER[@]}" -d "$SRC_DB" -Atc "$q")"
drill_null="$($PG psql "${PSQL_OWNER[@]}" -d "$DRILL_DB" -Atc "$q")"
[ "$src_null" = "$drill_null" ] || { echo "FAIL: documents with NULL sha256 differ ($src_null vs $drill_null)" >&2; exit 1; }
src_hash="$($PG psql "${PSQL_OWNER[@]}" -d "$SRC_DB" -Atc "SELECT md5(string_agg(id::text || sha256, ',' ORDER BY id)) FROM documents")"
drill_hash="$($PG psql "${PSQL_OWNER[@]}" -d "$DRILL_DB" -Atc "SELECT md5(string_agg(id::text || sha256, ',' ORDER BY id)) FROM documents")"
[ "$src_hash" = "$drill_hash" ] || { echo "FAIL: document (id, sha256) aggregate differs" >&2; exit 1; }
echo "  document aggregate md5: $src_hash"

echo "== verify: storage files byte-for-byte"
EXTRACT_DIR="$BACKUP_DIR/extracted"
mkdir -p "$EXTRACT_DIR"
tar -xzf "$BACKUP_DIR/files.tar.gz" -C "$EXTRACT_DIR"
fail=0
while IFS= read -r rel; do
  [ -z "$rel" ] && continue
  case "$rel" in ./) continue;; esac
  a="$(sha256sum "$STORAGE_DIR/$rel" | cut -d' ' -f1)"
  b="$(sha256sum "$EXTRACT_DIR/$rel" | cut -d' ' -f1)"
  if [ "$a" != "$b" ]; then echo "FAIL: storage mismatch $rel" >&2; fail=1; fi
done < "$BACKUP_DIR/files.listing"
[ "$fail" = "0" ] || exit 1

echo "== drill PASS: backup=$BACKUP_DIR db=$SRC_DB drill_db=$DRILL_DB"
echo "   source counts and document hashes verified; storage files byte-identical."
