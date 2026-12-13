# LedgerOps Observability (Stage 2)

_Metrics, scraping, alerting and dashboards. Application-side primitives
live in `backend/infrastructure/observability.py`; operator-side config
(Prometheus rules, Grafana dashboard) lives in
`infrastructure/observability/`. Incident procedures: `docs/RUNBOOK.md`._

## 1. Two-endpoint architecture (why the worker needs its own)

Prometheus registries are **per-process**: each Python process owns the
`ledgerops_*` series registered in its own memory, and a scrape only ever
sees the registry of the process it scrapes. LedgerOps runs two processes
that each own series the other cannot see:

| Series | Owned by | Written by |
|---|---|---|
| `ledgerops_http_requests_total`, `ledgerops_http_request_duration_seconds_*`, `ledgerops_build_info` | API | `MetricsMiddleware` / `setup_metrics()` in the API process |
| `ledgerops_provider_cost_usd_total` | Worker | `record_provider_cost_usd()` on the provider-call ledger path in the processing worker |
| `ledgerops_dlq_depth` (live increments) | Worker | `increment_dlq_depth()` in the Celery dead-letter handler |
| `ledgerops_processing_runs_queued` / `_running`, `ledgerops_dlq_depth` (DB counts) | Both (each scrape refreshes its own copy) | `refresh_ops_metrics()` |

So there are two scrape endpoints:

- **API** — `GET http://api:8000/metrics`. `MetricsMiddleware` refreshes the
  DB-backed gauges (`refresh_ops_metrics()`) on every scrape before the
  request passes through, so the API copy of the queued/running/DLQ counts
  is authoritative even if the worker is down. The HTTP counters only
  exist here.
- **Worker** — `GET http://worker:<WORKER_METRICS_PORT>/metrics`, served
  by `prometheus_client.start_http_server` in the worker process
  (started from the Celery `worker_ready` handler). This is the only
  place the provider-cost counter and the live DLQ increments exist.
  `start_worker_metrics_server()` also calls `refresh_ops_metrics()`
  once at start so the worker scrape carries the
  processing-runs series from the first scrape (needed by the
  `WorkerDown` alert); DB counts in the worker copy are **not** refreshed
  afterwards — read queued/running/DLQ-from-DB off the API job.

```
Prometheus ──15s scrape──▶ api:8000/metrics     (HTTP series + DB gauges)
           ──15s scrape──▶ worker:9104/metrics  (provider cost + DLQ incs)
           ──rules──▶ infrastructure/observability/alerts.yml ──▶ Alertmanager
Grafana ──PromQL──▶ Prometheus     (dashboard: grafana-dashboard.json)
```

## 2. Enabling the worker metrics endpoint

Default is off (`WORKER_METRICS_PORT=0`). To enable:

1. Set `WORKER_METRICS_PORT=9104` in the worker service environment.
2. Expose port `9104` on the **internal** network Prometheus scrapes
   over — do **not** publish it to the host/internet (see §3). In a
   compose deployment that means the port mapping may exist for the
   Prometheus container's network namespace only, e.g. the worker and
   Prometheus share a compose network and the target is `worker:9104`;
   no host port publish is required (if your compose setup publishes
   ports by default, bind the mapping to loopback or drop it — the
   scrape configs in `infrastructure/observability/prometheus.yml`
   already target `worker:9104`).
3. Restart the worker. `celery.worker.ready` startup logs plus a
   `observability.worker_metrics_server_started` line confirm the bind;
   a bind failure logs `observability.worker_metrics_server_failed` and
   the worker keeps running (metrics are best-effort, never fatal).

Note: the compose files are not changed by this stage — the env var and
port exposure above are operator/deployment wiring (see
`infrastructure/compose.staging.yml` service definitions).

## 3. Protecting the endpoints

### API (`METRICS_TOKEN`)

- Generate a token: `openssl rand -hex 32`.
- Set `METRICS_TOKEN=<token>` on the API service. When unset/empty the
  endpoint stays unauthenticated (the local-development default).
- When set, `MetricsMiddleware` requires, for `path == "/metrics"` only:
  `Authorization: Bearer <token>` **or** `X-Metrics-Token: <token>`,
  compared with `hmac.compare_digest`. A mismatch returns
  `401 {"error": "unauthorized"}` directly from the middleware without
  refreshing metrics or calling the app. Header/token values are never
  logged.
- Prometheus side: put the same token in a secret file mounted at
  `/opt/prometheus/secrets/metrics_token` (mode `600`, owned by the
  Prometheus user, single line) and uncomment `bearer_token_file` in
  `infrastructure/observability/prometheus.yml`. **No secret is committed
  to this repo.** Rotating the token = update both the API env and the
  secret file, then restart/refresh each side.

### Worker endpoint has no auth — segment the network

`prometheus_client.start_http_server` serves `/metrics` with **no
authentication hook**, and this stage does not add one in-process.
Treat the worker port as trusted-internal only:

- Scrape it only over a private network segment (compose internal
  network / VPC / NetworkPolicy); never publish it beyond that segment.
- If the port must cross a trust boundary, put it behind an
  authenticated reverse proxy or mTLS sidecar (operator-provisioned) —
  the application does not terminate scrape TLS/auth today.
- The payload is counts/costs/labels only (no tenant data, no secrets),
  but DLQ depth and provider spend are operationally sensitive; keep
  segmentation anyway.

## 4. Prometheus / Grafana / Alertmanager wiring

Operator-provisioned — **this repo does not run Prometheus, Grafana or
Alertmanager** (no compose service, no external collector). Ship the
files in `infrastructure/observability/`:

- **Prometheus**: mount `prometheus.yml` + `alerts.yml` into its config
  directory (e.g. `/etc/prometheus/`), or pass
  `--config.file=/etc/prometheus/prometheus.yml`. `rule_files: [alerts.yml]`
  resolves relative to the config directory. Jobs: `ledgerops-api`
  (`api:8000/metrics`, bearer-token file §3) and `ledgerops-worker`
  (`worker:9104/metrics`). Validate before deploy:
  `promtool check config prometheus.yml` and `promtool check rules alerts.yml`.
- **Grafana**: add Prometheus as a datasource, then import
  `grafana-dashboard.json` (title *LedgerOps Operations*) — or provision
  it via Grafana's file provisioning with the JSON under the dashboards
  provider path and a datasource provisioning entry named `prometheus`
  (the dashboard templates its datasource as `${DS_PROMETHEUS}`). Panels:
  DLQ depth, queued/running runs, HTTP rate + 5xx, request-duration p95,
  provider-cost burn (USD/h), build info.
- **Alertmanager**: example routing stub (operator file, not in repo) —
  point the scrape-side rules at it and replace the receiver:

  ```yaml
  # alertmanager.yml (operator-provisioned example)
  route:
    receiver: ledgerops-ops
    group_by: [alertname, severity]
    group_interval: 5m
    repeat_interval: 4h
  receivers:
    - name: ledgerops-ops
      webhook_configs:
        - url: "https://REPLACE-WITH-OPS-WEBHOOK"  # never commit real URLs/secrets
  inhibit_rules:
    - source_matchers: [alertname="ApiDown"]
      target_matchers: [alertname=~"HighErrorRate|ProcessingBacklog"]
      equal: []
  ```

## 5. Log retention

`LOG_RETENTION_DAYS` (`Settings.log_retention_days`, default 30) records
the intended application-log retention window. It is **not enforced by
application code** — enforcement is the platform log collector/rotation
policy (e.g. collector-side rotation/TTL keyed to the same value). Keep
the collector TTL and this setting in agreement when tuning either.

## 6. Alerts

Rules: `infrastructure/observability/alerts.yml`. Every alert annotates
`summary`, `description` and `runbook_url: docs/RUNBOOK.md`.

| Alert | Condition | Severity | Meaning / first check |
|---|---|---|---|
| `DLQDepthHigh` | `ledgerops_dlq_depth > 0` for 15m | warning | Dead-lettered tasks await replay. Inspect `dead_letter_tasks`, fix cause, replay/discard. |
| `DLQDepthCritical` | `ledgerops_dlq_depth > 10` for 15m | critical | Poison task or downstream outage likely. Stop the bleeding before replaying. |
| `ProcessingBacklog` | `ledgerops_processing_runs_queued > 100` for 15m | warning | Workers not draining QUEUED runs. First check the kill switch (§7), then worker health/capacity. |
| `HighErrorRate` | 5xx share of `ledgerops_http_requests_total` (`status=~"5.."`) > 5% over 10m | critical | API failing >5% of requests. Find the route/status in API logs before restarting. |
| `ProviderCostBurn` | `rate(ledgerops_provider_cost_usd_total[15m]) * 3600 > 1` for 15m | warning | > $1/hour provider spend. **Placeholder threshold — TODO tune** to the real budget. Check `provider_calls` cost drivers/volume. |
| `WorkerDown` | `absent(ledgerops_processing_runs_running{job="ledgerops-worker"})` for 5m | critical | Worker process/endpoint down (or `WORKER_METRICS_PORT` disabled — enable it or remove the rule). QUEUED runs stop draining. |
| `ApiDown` | `absent(ledgerops_http_requests_total{job="ledgerops-api"})` for 5m | critical | API down or unscrapeable. If `METRICS_TOKEN` was just enabled, check `bearer_token_file` first. |

## 7. Kill-switch cross-reference

`PROCESSING_PAUSED=true` (the processing kill switch) makes the
classify/extract task ack without claiming its run, so runs stay QUEUED
by design. Operationally that reads as a growing
`ledgerops_processing_runs_queued` and will eventually fire
`ProcessingBacklog` — check the kill switch before scaling workers.
Uploads/intake are unaffected by the pause. See `docs/RUNBOOK.md`.

## 8. Known limits

- **Per-process registries reset on restart.** Counters
  (`ledgerops_http_requests_total`, `ledgerops_provider_cost_usd_total`,
  histogram buckets) restart from zero per process; use `rate()`/`increase()`
  PromQL (as the dashboard/alerts do), never raw values, across restarts.
- **DB gauges are scrape-refreshed.** On the API they refresh per scrape
  (15s at the configured interval). In the worker copy they refresh once
  at metrics-server start; the worker's DLQ gauge additionally increments
  live on each dead-letter write. Read queued/running from the API job.
- **Worker endpoint is unauthenticated** (§3) — network segmentation is
  the control.
- **No collector is provisioned by this repo.** Prometheus, Grafana and
  Alertmanager are operator-run; `infrastructure/observability/` ships
  config/dashboard/rules only.
- **Gauges keep last-known values on DB failure** (`refresh_ops_metrics`
  is best-effort and never raises into a scrape), so a DB outage shows
  stale-but-present series rather than gaps on the API job.
- Error tracking (`report_error`) remains a log-only hook; no external
  tracker is wired by this stage.

## 9. Deployment verification

Run this section at every deployment that touches the API/worker
services, `METRICS_TOKEN`, scrape wiring, or
`infrastructure/observability/`. It verifies the deployed system,
not just the code: §9a/9b against the running deployment, §9c
against the shipped rules. The automated counterpart is
`tests/integration/test_metrics_endpoint_security.py` (real app +
middleware gate) plus `tests/unit/test_alert_rules.py` (alert and
dashboard exprs resolve against the registered metrics; no DB).

### 9a. Token enforcement (`METRICS_TOKEN`)

With `METRICS_TOKEN` set on the API service, verify each case
against the deployed API base URL (replace `<api-base>`; send the
token from outside the application network where possible):

- [ ] `GET /metrics` with no headers → `401 {"error": "unauthorized"}`,
      and the body contains no `ledgerops_` series (the middleware
      rejects before the endpoint; no registry leakage).
- [ ] `GET /metrics` with a wrong `Authorization: Bearer <token>` → `401`,
      no leakage.
- [ ] `GET /metrics` with a wrong `X-Metrics-Token: <token>` → `401`,
      no leakage.
- [ ] `GET /metrics` with the correct `Authorization: Bearer <token>` →
      `200` and the body contains `ledgerops_dlq_depth`.
- [ ] `GET /metrics` with the correct `X-Metrics-Token: <token>` → `200`.
- [ ] `GET /health` with no token → `200` (the gate is scoped to
      `path == "/metrics"` only; it must not lock out probes).
- [ ] With `METRICS_TOKEN` unset (local/dev only) → `GET /metrics`
      without headers → `200`. Never ship that state to an
      environment reachable outside the scrape network (§3).

Reverse-proxy / ingress notes:

- **`/metrics` must never be publicly routed.** Block the path at
  the edge (only the Prometheus scrape source may reach it), or
  serve it only on an internal listener/vhost. The token is a
  second control, not a license to publish the endpoint: a public
  `/metrics` with a guessed/leaked token exposes DLQ depth,
  provider spend and route cardinality.
- **Forward `Authorization` deliberately.** Many proxies strip or
  overwrite `Authorization` for application traffic (cookie/JWT
  deployments). Decide explicitly for the scrape path: either pass
  `Authorization` through on `/metrics` only, or standardize on
  `X-Metrics-Token` and allowlist-forward that header. A proxy
  that silently strips the header turns a correct Prometheus
  config into a permanent `401` — which then pages as `ApiDown`
  (§9b), so check the proxy rule before debugging Prometheus when
  a scrape starts failing after a proxy change. Conversely, never
  let a public proxy inject or forward user-supplied bearer tokens
  *to* `/metrics`; the edge deny above is the control.
- **Alternate-route audit.** There is exactly one Prometheus
  scrape route: `GET /metrics` in `apps/api/main.py`
  (`include_in_schema=False`, so it is absent from OpenAPI *by
  design*). Verify both surfaces: (1) the OpenAPI paths
  (`GET <api-base>/api/openapi.json`, e.g.
  `jq -r '.paths | keys[]'`) contain no second scrape-y path —
  the only `metrics` paths there are the cookie-authenticated
  business routes `/api/metrics/snapshots*`, which are not a
  Prometheus endpoint and must stay authenticated as such;
  (2) the runtime route table has exactly one `/metrics` route,
  e.g. from the deployment's Python environment:
  `python -c "from apps.api.main import create_app; app = create_app(); print([r.path for r in app.routes if getattr(r, 'path', '') == '/metrics'])"`
  → `['/metrics']`. A duplicate registration is the classic way a
  gate gets bypassed: the middleware matches the exact path
  `"/metrics"` only.

### 9b. Worker endpoint discovery — absent means page, not healthy

`WorkerDown` and `ApiDown` use `absent(...)` on purpose:
`absent(ledgerops_processing_runs_running{job="ledgerops-worker"})`
and `absent(ledgerops_http_requests_total{job="ledgerops-api"})`,
each `for: 5m`. When a scrape target disappears (process down,
port unbound, network cut), its series age out and `absent()`
fires — a missing worker/API endpoint must **page**, never read
as "no data, therefore healthy". Verify at deploy:

- [ ] Both targets are `up` in Prometheus (`up{job="ledgerops-worker"}`
      and `up{job="ledgerops-api"}`), and
      `ledgerops_processing_runs_running{job="ledgerops-worker"}` and
      `ledgerops_http_requests_total{job="ledgerops-api"}` return
      series. The worker series exists from the first scrape
      because `start_worker_metrics_server()` seeds the DB gauges
      at server start (§1/§2).
- [ ] The worker runs with `WORKER_METRICS_PORT` set (e.g. `9104`)
      and the startup log shows
      `observability.worker_metrics_server_started`. With the port
      unset/`0` the endpoint never binds and `WorkerDown` fires
      permanently *by design* — enable it or remove the rule under
      change control; do not silence it by deleting the alert
      without recording why.
- [ ] Compose/network publication: the worker metrics port stays
      on the **internal network only** that Prometheus scrapes
      over (§2/§3). Worker and Prometheus share a compose network
      and the target stays `worker:9104`; do **not** publish
      `9104` on the host/internet. If a host-based Prometheus
      truly needs it, bind the mapping to loopback only
      (`127.0.0.1:9104:9104`). Recall the worker server
      (`prometheus_client.start_http_server`) has **no auth** —
      network segmentation is the control, or put it behind an
      authenticated proxy/mTLS sidecar if it must cross a trust
      boundary.

### 9c. Firing test procedure

Static validation first (from the repo root; mount the files for
Prometheus itself per §4):

```bash
promtool check rules infrastructure/observability/alerts.yml
promtool check config infrastructure/observability/prometheus.yml
```

`check config` also loads `alerts.yml` via `rule_files`. Both must
pass before reloading/deploying Prometheus. Then exercise a real
firing path in **staging only** — do not manufacture conditions in
production:

1. **DLQ alert (manual).** Create a poison DLQ entry in staging —
   either drive a task that exhausts its retries into
   `dead_letter_tasks` via the normal worker path, or insert a
   staging-only dead-letter row with your ops tooling. The API
   scrape refreshes `ledgerops_dlq_depth` from the DB (§1), so
   after the next scrape the gauge is `≥ 1`; watch
   `DLQDepthHigh` go pending → firing after its `for: 15m`
   (that duration is the point of the exercise — confirm the
   Alertmanager notification, not just the Prometheus state).
   `DLQDepthCritical` needs depth `> 10` for 15m; only stack
   staging entries if you specifically need to prove it. Clean
   up by replaying/discarding the entry per `docs/RUNBOOK.md`
   and confirm the alert resolves.
2. **Absent-series alerts (manual).** In staging, stop the worker
   scrape (e.g. restart the worker with `WORKER_METRICS_PORT=0`)
   and confirm `WorkerDown` fires after 5m; restore it. Repeat
   equivalently for the API target/`ApiDown` only if a maintenance
   window makes it safe.
3. **Rule-unit alternative.** Where the deployment maintains a
   PromQL test file alongside the mounted rules (operator-owned;
   none is committed to this repo), exercise firing without
   touching staging data:
   `promtool test rules <maintained-test-file>.yml`, with
   scenarios that hold each expr true past its `for:` duration
   and assert the alert name fires. Whichever route you take,
   record which alerts were proven firing at this deployment.

### 9d. Threshold tuning note

`ProviderCostBurn` ships with a **placeholder** threshold:
`rate(ledgerops_provider_cost_usd_total[15m]) * 3600 > 1` for 15m,
i.e. > $1/hour sustained (§6, flagged `TODO(tune)` in
`alerts.yml`). It is not derived from any provider budget. Before
relying on it in an environment, tune the `> 1` (and
`for:`) in `alerts.yml` to that environment's real provider
budget/burn-rate policy, reload Prometheus (`promtool check
rules/…` first), and update the §6 table in the same change.
Until then, treat a firing `ProviderCostBurn` as "spend is
non-trivial — check `provider_calls`", not as a budget breach,
and treat silence as no signal at all.
