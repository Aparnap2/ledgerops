"""OpenTelemetry tracing, trace-context propagation and Prometheus metrics.

Vendor-neutral foundation (Stage 1, T-0.11):

* Tracing is OFF / no-op by default. Set ``OTEL_TRACES_EXPORTER=console`` for
  local debugging or ``OTEL_TRACES_EXPORTER=otlp`` with
  ``OTEL_EXPORTER_OTLP_ENDPOINT`` to ship spans to any OTLP collector.
* ``/metrics`` serves Prometheus text with service/environment labels.
  It is unauthenticated by design for local use — restrict it at the ingress
  in production (Stage 2, T-6.3).
* Celery tasks propagate W3C trace-context through task headers:
  producers call :func:`inject_headers`, the worker base task extracts it.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any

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
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.infrastructure.config import Settings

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
    BUILD_INFO.labels(
        service=settings.service_name,
        environment=settings.environment,
        version=settings.service_version,
    ).set(1)


class MetricsMiddleware:
    """Count HTTP requests and latency with route-template labels.

    Route templates (not raw paths) keep label cardinality bounded.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/metrics":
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
