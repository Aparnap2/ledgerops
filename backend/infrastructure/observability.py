"""OpenTelemetry tracing, trace-context propagation and Prometheus metrics.

Vendor-neutral foundation (Stage 1, T-0.11):

* Tracing is OFF / no-op by default. Set ``OTEL_TRACES_EXPORTER=console`` for
  local debugging or ``OTEL_TRACES_EXPORTER=otlp`` with
  ``OTEL_EXPORTER_OTLP_ENDPOINT`` to ship spans to any OTLP collector.
* ``/metrics`` serves Prometheus text with service/environment labels.
  When ``METRICS_TOKEN`` is configured the API endpoint requires
  ``Authorization: Bearer <token>`` or ``X-Metrics-Token`` (constant-time
  compared, Stage 2); unconfigured it stays open for local use. The
  worker process serves its own registry on ``WORKER_METRICS_PORT``
  (see :func:`start_worker_metrics_server`) because the provider-cost
  counter and DLQ increments live in worker-process memory and are
  invisible to the API process.
* Celery tasks propagate W3C trace-context through task headers:
  producers call :func:`inject_headers`, the worker base task extracts it.
* Ops gauges (T-6.3): ``ledgerops_dlq_depth``,
  ``ledgerops_processing_runs_queued`` and
  ``ledgerops_processing_runs_running`` are refreshed from the database by
  :func:`refresh_ops_metrics`. ``MetricsMiddleware`` invokes that refresh
  (best-effort) before passing a ``/metrics`` scrape through, so no
  endpoint change in ``apps/api/main.py`` is needed. Counts must run on
  the owner (RLS-bypassing) engine — the default source is
  ``Settings.database_url_sync`` (as recorded by :func:`setup_metrics`) —
  because an app-role connection without tenant context would see zero
  rows under RLS. The DLQ gauge is additionally incremented by the worker
  failure handler when a task is dead-lettered.
* ``ledgerops_provider_cost_usd_total`` is a best-effort counter fed (via
  :func:`record_provider_cost_usd`) from the provider-call ledger path in
  the processing worker; a metrics failure never masks the ledger write.
* Processing kill switch (T-6.3): ``Settings.processing_paused``
  (env ``PROCESSING_PAUSED``) makes ``classify_and_extract`` ack with
  ``{"paused": True}`` before claiming its run, leaving the run QUEUED.
* Log retention: ``Settings.log_retention_days`` (default 30) documents
  the intended retention window for application logs. This module does
  not enforce it — enforcement belongs to the platform log
  collector/rotation policy (an ops concern), so no retention code runs
  in-process.
* Error tracking: :func:`report_error` is the extension point for an
  external tracker (e.g. Sentry). It is currently a log-only no-op hook
  and must never raise into its callers (the DLQ path calls it after a
  dead-letter write).
"""

from __future__ import annotations

import hmac
import json
import math
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from decimal import Decimal
from typing import Any

import prometheus_client
import structlog
from opentelemetry import context as context_api
from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.trace import Tracer
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.infrastructure.config import Settings, get_settings

logger = structlog.get_logger(__name__)

_provider: TracerProvider | None = None
_attached_exporters: set[int] = set()

HTTP_REQUESTS_TOTAL = Counter(
    "ledgerops_http_requests_total",
    "Total HTTP requests by method, route template and status",
    ["method", "route", "status"],
)
HTTP_REQUEST_DURATION = Histogram(
    "ledgerops_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
BUILD_INFO = Gauge(
    "ledgerops_build_info",
    "Build information (always 1)",
    ["service", "environment", "version"],
)
DB_POOL_SIZE = Gauge("ledgerops_db_pool_size", "Database connection pool size")
DB_POOL_CHECKED_OUT = Gauge(
    "ledgerops_db_pool_checked_out", "Database connections currently checked out"
)
# Ops gauges (T-6.3). Refreshed from the database on /metrics scrape via
# refresh_ops_metrics() (wired through MetricsMiddleware); the DLQ gauge is
# also incremented by the Celery failure handler on a dead-letter write.
DLQ_DEPTH = Gauge("ledgerops_dlq_depth", "Dead-letter task rows awaiting replay")
PROCESSING_RUNS_QUEUED = Gauge(
    "ledgerops_processing_runs_queued", "Processing runs in QUEUED status"
)
PROCESSING_RUNS_RUNNING = Gauge(
    "ledgerops_processing_runs_running", "Processing runs in RUNNING status"
)
PROVIDER_COST_USD_TOTAL = Counter(
    "ledgerops_provider_cost_usd_total", "Cumulative provider spend in USD (ledger-fed)"
)

_ops_counts: dict[str, float] = {
    "dlq_depth": 0.0,
    "processing_runs_queued": 0.0,
    "processing_runs_running": 0.0,
}
_ops_metrics_database_url: str | None = None
_worker_metrics_started: bool = False


def _pool_value(method: str) -> float:
    try:
        from backend.infrastructure.database.engine import _engine

        if _engine is None:
            return 0.0
        pool: Any = _engine.sync_engine.pool
        fn = getattr(pool, method, None)
        if callable(fn):
            return float(fn())
        inner = getattr(pool, "_pool", None)
        inner_fn = getattr(inner, method, None) if inner is not None else None
        return float(inner_fn()) if callable(inner_fn) else 0.0
    except Exception:
        return 0.0


DB_POOL_SIZE.set_function(lambda: _pool_value("size"))
DB_POOL_CHECKED_OUT.set_function(lambda: _pool_value("checkedout"))


def setup_metrics(settings: Settings) -> None:
    """Record build info. Safe to call on every app creation."""
    global _ops_metrics_database_url
    _ops_metrics_database_url = settings.database_url_sync
    BUILD_INFO.labels(
        service=settings.service_name,
        environment=settings.environment,
        version=settings.service_version,
    ).set(1)


def increment_dlq_depth(amount: float = 1.0) -> None:
    """Best-effort DLQ gauge increment (worker dead-letter path).

    Never raises: a metrics failure must not mask the original task
    failure or break acknowledgement handling.
    """
    try:
        DLQ_DEPTH.inc(amount)
        _ops_counts["dlq_depth"] = _ops_counts.get("dlq_depth", 0.0) + amount
    except Exception:
        logger.warning("observability.dlq_depth_inc_failed", exc_info=True)


def record_provider_cost_usd(cost_usd: object) -> None:
    """Best-effort provider-spend counter increment. Never raises.

    Accepts the ledger's cost representations (``Decimal``/``int``/
    ``float``/numeric ``str``); ``None``, non-numeric, non-finite and
    non-positive values are ignored (the ledger row is unaffected).
    """
    try:
        if cost_usd is None or isinstance(cost_usd, bool):
            return
        if isinstance(cost_usd, (int, float, Decimal)):
            amount = float(cost_usd)
        elif isinstance(cost_usd, str):
            amount = float(cost_usd.strip())
        else:
            return
        if not math.isfinite(amount) or amount <= 0:
            return
        PROVIDER_COST_USD_TOTAL.inc(amount)
    except Exception:
        logger.warning("observability.provider_cost_inc_failed", exc_info=True)


def report_error(exc: BaseException | None = None, *, context: str | None = None) -> None:
    """Error-tracking extension point. Currently a log-only no-op.

    Wire an external tracker (e.g. Sentry) here: no SDK is bundled and
    nothing is sent anywhere today. The DLQ path in the worker failure
    handler already calls this after a dead-letter attempt. This hook
    must never raise into its callers.
    """
    # The hook itself must never mask the call path.
    with suppress(Exception):
        logger.warning(
            "observability.report_error",
            error_type=type(exc).__name__ if exc is not None else None,
            context=context,
            exc_info=exc is not None,
        )


OpsMetricsSource = Engine | Connection | Session | Callable[[], Any] | str | None


def _ops_engine_for_url(url: str) -> Engine:
    if url.startswith("postgresql"):
        return create_engine(url, connect_args={"connect_timeout": 2})
    return create_engine(url)


@contextmanager
def _ops_execution(source: object) -> Iterator[Any]:
    if source is None or isinstance(source, str):
        if source is None and _ops_metrics_database_url is None:
            from backend.infrastructure.config import get_settings

            url = get_settings().database_url_sync
        else:
            url = source or _ops_metrics_database_url or ""
        engine = _ops_engine_for_url(url)
        try:
            with engine.connect() as conn:
                yield conn
        finally:
            engine.dispose()
    elif isinstance(source, Engine):
        with source.connect() as conn:
            yield conn
    elif isinstance(source, (Connection, Session)):
        yield source
    elif callable(source):
        produced = source()
        if isinstance(produced, Engine):
            with produced.connect() as conn:
                yield conn
        elif isinstance(produced, (Connection, Session)):
            try:
                yield produced
            finally:
                if isinstance(produced, Session):
                    with suppress(Exception):
                        produced.close()
        elif hasattr(produced, "execute"):
            yield produced
        else:
            raise TypeError(f"unsupported ops metrics source: {type(produced).__name__}")
    else:
        raise TypeError(f"unsupported ops metrics source: {type(source).__name__}")


def refresh_ops_metrics(engine_or_session_factory: OpsMetricsSource = None) -> dict[str, float]:
    """Refresh DLQ/queue gauges from the database. Best-effort, never raises.

    ``engine_or_session_factory`` may be a synchronous SQLAlchemy
    ``Engine``, a ``Connection``/``Session``, a zero-argument factory
    returning one of those (e.g. a ``sessionmaker``), a sync database
    URL string, or ``None`` (the owner engine from
    ``Settings.database_url_sync``, overridable via :func:`setup_metrics`).
    Use an owner/RLS-bypassing connection: tenant-scoped connections
    without context would count zero rows.

    On any failure the gauges keep their last known values and a copy of
    those counts is returned.
    """
    try:
        with _ops_execution(engine_or_session_factory) as conn:
            dlq_depth = conn.execute(text("SELECT count(*) FROM dead_letter_tasks")).scalar_one()
            queued = conn.execute(
                text("SELECT count(*) FROM processing_runs WHERE status = 'QUEUED'")
            ).scalar_one()
            running = conn.execute(
                text("SELECT count(*) FROM processing_runs WHERE status = 'RUNNING'")
            ).scalar_one()
            if isinstance(conn, Session):
                conn.rollback()
    except Exception:
        logger.warning("observability.ops_metrics_refresh_failed", exc_info=True)
        return dict(_ops_counts)
    counts = {
        "dlq_depth": float(dlq_depth),
        "processing_runs_queued": float(queued),
        "processing_runs_running": float(running),
    }
    DLQ_DEPTH.set(counts["dlq_depth"])
    PROCESSING_RUNS_QUEUED.set(counts["processing_runs_queued"])
    PROCESSING_RUNS_RUNNING.set(counts["processing_runs_running"])
    _ops_counts.update(counts)
    return dict(counts)


def start_worker_metrics_server(port: int) -> bool:
    """Serve this process's Prometheus registry over HTTP (worker only).

    The provider-cost counter and the DLQ gauge increments live in the
    Celery worker's memory; the API process cannot see them. So when
    ``WORKER_METRICS_PORT`` is set (> 0) the worker exposes its own
    ``/metrics`` endpoint (default prometheus_client path) for a second
    Prometheus scrape job, while the API endpoint keeps refreshing the
    DB-backed gauges per scrape as before.

    Best-effort and once-per-process: ``port <= 0`` or an already-started
    server is a no-op returning ``False``; bind failures are logged and
    swallowed (metrics must never take the worker down). Returns ``True``
    only when this call actually started the server. The DB ops gauges
    are refreshed once at start so the worker scrape carries the
    ``ledgerops_processing_runs_*`` / ``ledgerops_dlq_depth`` series
    (e.g. for the ``WorkerDown`` absent() alert) from the first scrape.
    """
    global _worker_metrics_started
    if port <= 0 or _worker_metrics_started:
        return False
    try:
        prometheus_client.start_http_server(port, registry=REGISTRY)
        refresh_ops_metrics()
    except Exception:
        logger.warning("observability.worker_metrics_server_failed", port=port, exc_info=True)
        return False
    _worker_metrics_started = True
    logger.info("observability.worker_metrics_server_started", port=port)
    return True


def _configured_metrics_token() -> str | None:
    """The configured scrape token, or ``None`` when unset/empty (local default)."""
    token = get_settings().metrics_token
    if token is None:
        return None
    return token.get_secret_value() or None


def _metrics_token_matches(scope: Scope, expected: str) -> bool:
    """Constant-time check of ``Authorization: Bearer`` / ``X-Metrics-Token``.

    Header values are never logged.
    """
    expected_bytes = expected.encode("utf-8")
    for raw_name, raw_value in scope.get("headers") or []:
        name = raw_name.decode("latin-1").lower()
        value = raw_value.decode("latin-1")
        if name == "authorization":
            scheme, _, presented = value.partition(" ")
            if (
                scheme.lower() == "bearer"
                and presented.strip()
                and hmac.compare_digest(presented.strip().encode("utf-8"), expected_bytes)
            ):
                return True
        elif name == "x-metrics-token" and hmac.compare_digest(
            value.strip().encode("utf-8"), expected_bytes
        ):
            return True
    return False


async def _send_metrics_unauthorized(send: Send) -> None:
    body = json.dumps({"error": "unauthorized"}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                [b"content-type", b"application/json"],
                [b"content-length", str(len(body)).encode("ascii")],
                [b"www-authenticate", b"Bearer"],
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class MetricsMiddleware:
    """Count HTTP requests and latency with route-template labels.

    Route templates (not raw paths) keep label cardinality bounded.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("path") == "/metrics":
            # Stage 2 token gate: when METRICS_TOKEN is configured, require
            # a matching Bearer / X-Metrics-Token header before anything
            # else — an unauthenticated scrape costs no DB refresh and
            # never reaches the app. Unconfigured token = local default
            # (pass through). Token values are never logged.
            expected_token = _configured_metrics_token()
            if expected_token is not None and not _metrics_token_matches(scope, expected_token):
                logger.warning("observability.metrics_unauthorized")
                await _send_metrics_unauthorized(send)
                return
            # Refresh DB-backed ops gauges on scrape (T-6.3). Best-effort:
            # refresh_ops_metrics never raises, so a DB hiccup cannot break
            # the scrape itself. This seam is why apps/api/main.py needs
            # no change for the gauges to stay current.
            refresh_ops_metrics()
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET"))
        status_code = 500
        started = time.perf_counter()

        async def send_with_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        finally:
            route = scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            HTTP_REQUESTS_TOTAL.labels(method=method, route=template, status=str(status_code)).inc()
            HTTP_REQUEST_DURATION.labels(method=method, route=template).observe(
                time.perf_counter() - started
            )


def render_metrics(registry: CollectorRegistry | None = None) -> tuple[bytes, str]:
    return generate_latest(registry or REGISTRY), CONTENT_TYPE_LATEST


def _default_exporter(settings: Settings) -> SpanExporter | None:
    mode = settings.otel_traces_exporter.strip().lower()
    if mode == "console":
        return ConsoleSpanExporter()
    if mode == "otlp":
        if settings.otel_exporter_otlp_endpoint:
            return OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint)
        return OTLPSpanExporter()
    if mode not in ("", "none"):
        logger.warning("otel.exporter_unknown", exporter=mode)
    return None


def setup_tracing(settings: Settings, *, exporter: SpanExporter | None = None) -> TracerProvider:
    """Install the global tracer provider exactly once per process."""
    global _provider
    if _provider is not None:
        if exporter is not None:
            attach_span_exporter(exporter)
        return _provider

    resource = Resource.create(
        {
            "service.name": settings.service_name,
            "service.version": settings.service_version,
            "deployment.environment": settings.environment,
        }
    )
    provider = TracerProvider(resource=resource)
    chosen = exporter or _default_exporter(settings)
    if chosen is not None:
        provider.add_span_processor(SimpleSpanProcessor(chosen))
        _attached_exporters.add(id(chosen))
    trace.set_tracer_provider(provider)
    _provider = provider
    return provider


def attach_span_exporter(exporter: SpanExporter) -> None:
    """Attach an exporter to the installed provider (used by tests)."""
    if _provider is None or id(exporter) in _attached_exporters:
        return
    _provider.add_span_processor(SimpleSpanProcessor(exporter))
    _attached_exporters.add(id(exporter))


def get_tracer(name: str = "ledgerops") -> Tracer:
    return trace.get_tracer(name)


def inject_headers(headers: Mapping[str, str] | None = None) -> dict[str, str]:
    """Inject the current W3C trace context into a headers dict."""
    carrier: dict[str, str] = dict(headers or {})
    propagate.inject(carrier)
    return carrier


def extract_context(headers: Mapping[str, Any]) -> context_api.Context:
    return propagate.extract(dict(headers))


@contextmanager
def traced_span(
    name: str,
    headers: Mapping[str, Any] | None = None,
    tracer_name: str = "ledgerops",
) -> Any:
    """Start a span as a child of the remote context in ``headers`` (if any)."""
    context = extract_context(headers) if headers else None
    with get_tracer(tracer_name).start_as_current_span(name, context=context) as span:
        yield span


def current_trace_ids() -> tuple[str, str] | None:
    """(trace_id, span_id) hex strings for the current span, or None."""
    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return None
    return format(span_context.trace_id, "032x"), format(span_context.span_id, "016x")


def shutdown_tracing() -> None:
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None
        _attached_exporters.clear()
