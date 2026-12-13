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
