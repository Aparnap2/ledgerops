"""Unit tests for tracing propagation, log processors, metrics and the worker."""

import logging

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from backend.infrastructure.config import Settings
from backend.infrastructure.logging import (
    configure_logging,
    redact_processor,
    trace_context_processor,
)
from backend.infrastructure.observability import (
    HTTP_REQUESTS_TOTAL,
    attach_span_exporter,
    current_trace_ids,
    get_tracer,
    inject_headers,
    render_metrics,
    setup_metrics,
    setup_tracing,
    traced_span,
)

pytestmark = pytest.mark.unit


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def tracing() -> InMemorySpanExporter:
    setup_tracing(_settings())
    exporter = InMemorySpanExporter()
    attach_span_exporter(exporter)
    return exporter


def test_trace_processor_adds_ids_inside_a_span(tracing: InMemorySpanExporter) -> None:
    with get_tracer("test").start_as_current_span("outer") as span:
        expected = span.get_span_context()
        processed = trace_context_processor(None, "info", {"event": "x"})

    assert processed["trace_id"] == format(expected.trace_id, "032x")
    assert processed["span_id"] == format(expected.span_id, "016x")
    assert len(str(processed["trace_id"])) == 32
    assert len(str(processed["span_id"])) == 16


def test_trace_processor_omits_ids_outside_a_span() -> None:
    setup_tracing(_settings())
    processed = trace_context_processor(None, "info", {"event": "x"})
    assert "trace_id" not in processed
    assert "span_id" not in processed


def test_redaction_still_masks_secrets(tracing: InMemorySpanExporter) -> None:
    processed = redact_processor(
        None, "info", {"event": "x", "password": "hunter2", "nested": {"token": "abc"}}
    )
    assert processed["password"] == "***REDACTED***"
    assert processed["nested"]["token"] == "***REDACTED***"


def test_inject_and_extract_preserve_the_trace(tracing: InMemorySpanExporter) -> None:
    with get_tracer("test").start_as_current_span("producer") as producer_span:
        producer_ids = current_trace_ids()
        assert producer_ids is not None
        headers = inject_headers({"x-custom": "keep-me"})

    assert headers["x-custom"] == "keep-me"
    assert "traceparent" in headers
    assert producer_ids[0] in headers["traceparent"]

    with traced_span("consumer", headers) as consumer_span:
        consumer_ids = current_trace_ids()
        assert consumer_ids is not None
        assert (
            consumer_span.get_span_context().trace_id == producer_span.get_span_context().trace_id
        )

    assert consumer_ids[0] == producer_ids[0]
    assert consumer_ids[1] != producer_ids[1]


def test_metrics_render_series_with_labels(tracing: InMemorySpanExporter) -> None:
    settings = _settings(service_name="ledgerops-test")
    setup_metrics(settings)
    HTTP_REQUESTS_TOTAL.labels(method="GET", route="/__observability_test__", status="599").inc()

    body, content_type = render_metrics()
    text = body.decode("utf-8")

    assert "text/plain" in content_type
    assert "ledgerops_http_requests_total" in text
    assert 'route="/__observability_test__"' in text
    assert 'status="599"' in text
    assert 'service="ledgerops-test"' in text
    assert "ledgerops_db_pool_size" in text


def test_celery_task_continues_the_producer_trace(tracing: InMemorySpanExporter) -> None:
    from apps.worker.celery_app import app
    from apps.worker.tasks import ping

    previous = app.conf.task_always_eager
    app.conf.task_always_eager = True
    try:
        with get_tracer("test").start_as_current_span("producer") as producer_span:
            producer_trace_id = format(producer_span.get_span_context().trace_id, "032x")
            result = ping.apply_async().get(timeout=5)
    finally:
        app.conf.task_always_eager = previous

    assert result["status"] == "pong"
    assert result["trace_id"] == producer_trace_id

    task_spans = [
        span
        for span in tracing.get_finished_spans()
        if span.name == "celery.ledgerops.health.ping"
        and format(span.context.trace_id, "032x") == producer_trace_id
    ]
    assert task_spans, "worker span did not continue the producer trace"
    assert task_spans[0].attributes["messaging.task.name"] == "ledgerops.health.ping"


def test_worker_lifecycle_logs_are_emitted(tracing: InMemorySpanExporter) -> None:
    from apps.worker.celery_app import app
    from apps.worker.tasks import ping

    configure_logging(_settings())

    records: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    worker_logger = logging.getLogger("apps.worker.celery_app")
    # Earlier in-process tests can leave this logger disabled (Celery/logging
    # subsystem state); re-enable so handler capture observes emission.
    worker_logger.disabled = False
    handler = _Collect(level=logging.INFO)
    worker_logger.addHandler(handler)
    worker_logger.setLevel(logging.INFO)
    previous = app.conf.task_always_eager
    app.conf.task_always_eager = True
    try:
        with get_tracer("test").start_as_current_span("producer") as producer_span:
            ping.apply_async().get(timeout=5)
    finally:
        app.conf.task_always_eager = previous
        worker_logger.removeHandler(handler)

    text = "\n".join(records)
    assert "celery.task.started" in text, (
        f"records={records!r} logger={worker_logger} level={worker_logger.level} "
        f"effective={worker_logger.getEffectiveLevel()} handlers={worker_logger.handlers} "
        f"parent={worker_logger.parent} parent_handlers={worker_logger.parent.handlers if worker_logger.parent else None} "
        f"disabled={worker_logger.disabled} propagate={worker_logger.propagate}"
    )
    assert "celery.task.completed" in text
    assert "ledgerops.health.ping" in text
    # Lifecycle logs carry the task span's trace id.
    assert format(producer_span.get_span_context().trace_id, "032x") in text


def test_no_span_context_outside_tracing() -> None:
    assert trace.get_current_span().get_span_context().is_valid is False
    assert current_trace_ids() is None
