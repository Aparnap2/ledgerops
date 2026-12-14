#!/usr/bin/env bash
# One-command synthetic demo of the purchase-invoice workflow.
#
#   scripts/demo.sh up      # start everything, seed the five scenarios
#   scripts/demo.sh seed    # (re)run the idempotent demo upload
#   scripts/demo.sh status  # what is running
#   scripts/demo.sh down    # stop processes + containers (data kept)
#   scripts/demo.sh reset   # stop and wipe demo data (run `up` afterwards)
#
# Everything is local and synthetic: stub extractor, committed fixtures,
# no paid APIs, no customer documents. State lives in .demo/ and the
# ledgerops-demo compose volumes only.
set -euo pipefail
cd "$(dirname "$0")/.."

ROOT=$(pwd)
DEMO_DIR="$ROOT/.demo"
LOG_DIR="$DEMO_DIR/logs"
PID_DIR="$DEMO_DIR/pids"
API_PORT=8010
WEB_PORT=3010
PG_PORT=5444
REDIS_PORT=6391
OWNER_EMAIL="owner@demo-firm.example"

# Generate a random, hex-only demo password (no shared default).
generate_demo_password() {
  local chars="0123456789abcdef"
  local pw="" i
  for i in $(seq 1 32); do
    pw+="${chars:RANDOM % ${#chars}:1}"
  done
  printf '%s' "$pw"
}

# Demo credentials: when DEMO_OWNER_PASSWORD is not set, a random
# password is generated once per demo instance and persisted in
# .demo/demo-password (mode 0600). DEMO_PG_PASSWORD may still override
# the Postgres password independently.
DEMO_PASSWORD="${DEMO_OWNER_PASSWORD:-}"
if [ -z "$DEMO_PASSWORD" ]; then
  mkdir -p "$DEMO_DIR"
  DEMO_PASSWORD_FILE="$DEMO_DIR/demo-password"
  if [ -f "$DEMO_PASSWORD_FILE" ]; then
    DEMO_PASSWORD="$(<"$DEMO_PASSWORD_FILE")"
  else
    DEMO_PASSWORD="$(generate_demo_password)"
    (umask 077 && printf '%s' "$DEMO_PASSWORD" >"$DEMO_PASSWORD_FILE")
    chmod 600 "$DEMO_PASSWORD_FILE"
  fi
fi
export DEMO_OWNER_PASSWORD="$DEMO_PASSWORD"
DEMO_PG_PASSWORD="${DEMO_PG_PASSWORD:-$DEMO_PASSWORD}"
export DEMO_PG_PASSWORD

# --- demo-only environment (never production values) -----------------------
export ENVIRONMENT=local
export LOG_LEVEL=INFO
export DATABASE_URL="postgresql+asyncpg://ledgerops_app:ledgerops_app_local_dev@localhost:${PG_PORT}/ledgerops"
export DATABASE_URL_SYNC="postgresql+psycopg://ledgerops_owner:${DEMO_PG_PASSWORD}@localhost:${PG_PORT}/ledgerops"
export APP_DATABASE_USER=ledgerops_app
export APP_DATABASE_PASSWORD=ledgerops_app_local_dev
export REDIS_URL="redis://localhost:${REDIS_PORT}/0"
export STORAGE_BACKEND=local
export LOCAL_STORAGE_ROOT="$DEMO_DIR/storage"
export AI_PROVIDER=stub
export EXTRACTION_FIXTURE_PATH="$ROOT/demo/fixtures/extraction.json"
export JWT_SECRET=demo-local-only-not-a-real-secret
export COOKIE_SECURE=false
export WEB_ORIGIN="http://localhost:${WEB_PORT}"
export NEXT_PUBLIC_API_BASE_URL="http://localhost:${API_PORT}"
export OTEL_TRACES_EXPORTER=none
export DEMO_API_BASE_URL="http://localhost:${API_PORT}"

compose() { docker compose -f docker-compose.demo.yml "$@"; }

port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

wait_http() {
  local url=$1 name=$2 tries=120
  until curl -fsS -o /dev/null "$url" 2>/dev/null; do
    tries=$((tries - 1))
    if [ "$tries" -le 0 ]; then
      echo "timed out waiting for $name at $url" >&2
      return 1
    fi
    sleep 1
  done
}

start_proc() {
  local name=$1; shift
  local log="$LOG_DIR/$name.log"
  nohup "$@" >"$log" 2>&1 &
  echo $! >"$PID_DIR/$name.pid"
  echo "  started $name (pid $(cat "$PID_DIR/$name.pid")) -> $log"
}

stop_procs() {
  if [ -d "$PID_DIR" ]; then
    for pidfile in "$PID_DIR"/*.pid; do
      [ -e "$pidfile" ] || continue
      local name pid
      name=$(basename "$pidfile" .pid)
      pid=$(cat "$pidfile")
      if kill -0 "$pid" 2>/dev/null; then
        # Celery/Next spawn children; kill the process group of the wrapper.
        pkill -P "$pid" 2>/dev/null || true
        kill "$pid" 2>/dev/null || true
        echo "  stopped $name (pid $pid)"
      fi
      rm -f "$pidfile"
    done
  fi
}

seed() {
  echo "-> seeding synthetic demo tenant"
  uv run python -m scripts.demo_seed --api-base-url "$DEMO_API_BASE_URL"
}

up() {
  for port in "$API_PORT" "$WEB_PORT"; do
    if port_busy "$port"; then
      echo "port $port is already in use; another API/web is running (scripts/demo.sh down?)" >&2
      exit 1
    fi
  done
  # Infra ports may already belong to this demo stack (left running on purpose).
  if [ -z "$(compose ps -q 2>/dev/null)" ]; then
    for port in "$PG_PORT" "$REDIS_PORT"; do
      if port_busy "$port"; then
        echo "port $port is in use by something other than the demo stack" >&2
        exit 1
      fi
    done
  fi
  mkdir -p "$LOG_DIR" "$PID_DIR" "$LOCAL_STORAGE_ROOT"

  echo "-> starting demo postgres (:$PG_PORT) and redis (:$REDIS_PORT)"
  # --wait is the repo convention: block until every healthcheck passes.
  compose up -d --wait

  echo "-> applying migrations"
  uv run alembic upgrade head >"$LOG_DIR/migrate.log" 2>&1
  uv run python -m scripts.bootstrap_roles >>"$LOG_DIR/migrate.log" 2>&1

  echo "-> provisioning demo firm"
  uv run python -m scripts.demo_seed --provision-only >"$LOG_DIR/provision.log" 2>&1

  echo "-> starting API, worker, beat, web"
  start_proc api uv run uvicorn apps.api.main:app --host 127.0.0.1 --port "$API_PORT"
  start_proc worker uv run celery -A apps.worker.celery_app worker --loglevel=info --concurrency=2
  start_proc beat uv run celery -A apps.worker.celery_app beat --loglevel=info
  wait_http "http://127.0.0.1:${API_PORT}/health" "API"

  seed

  echo "-> building and starting the web app (first build takes a minute)"
  pnpm -C apps/web build >"$LOG_DIR/web-build.log" 2>&1
  start_proc web pnpm -C apps/web start --port "$WEB_PORT"
  wait_http "http://127.0.0.1:${WEB_PORT}/login" "web"

  cat <<EOF

Demo ready (synthetic data only):
  web       http://localhost:${WEB_PORT}
  api docs  http://localhost:${API_PORT}/api/docs
  sign in   ${OWNER_EMAIL} / ${DEMO_PASSWORD}

Scenarios to open: Acme Traders (clean, missing total), Bluepeak Retail
(total mismatch) and Sunrise Papers (duplicate pair). See docs/DEMO_WALKTHROUGH.md.
Stop with: scripts/demo.sh down   |   wipe: scripts/demo.sh reset
EOF
}

down() {
  echo "-> stopping demo processes"
  stop_procs
  echo "-> stopping demo containers"
  compose down
}

reset() {
  down
  echo "-> deleting demo volumes and local state (synthetic data only)"
  compose down -v
  rm -rf "$DEMO_DIR"
}

status() {
  echo "processes:"
  if [ -d "$PID_DIR" ]; then
    for pidfile in "$PID_DIR"/*.pid; do
      [ -e "$pidfile" ] || continue
      local name pid state
      name=$(basename "$pidfile" .pid)
      pid=$(cat "$pidfile")
      if kill -0 "$pid" 2>/dev/null; then state=running; else state=stopped; fi
      echo "  $name: $state (pid $pid)"
    done
  fi
  echo "containers:"
  compose ps
  printf 'api health: '; curl -fsS -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:${API_PORT}/health" || echo unreachable
  printf 'web login:  '; curl -fsS -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:${WEB_PORT}/login" || echo unreachable
}

case "${1:-up}" in
  up) up ;;
  down) down ;;
  reset) reset ;;
  status) status ;;
  seed) seed ;;
  *)
    echo "usage: scripts/demo.sh {up|down|reset|status|seed}" >&2
    exit 2
    ;;
esac
