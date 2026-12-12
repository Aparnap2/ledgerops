"""Unit tests for T-6.3 ops observability.

Covers the kill-switch gate at the processing-task entry, ops gauge /
provider-cost metric registration and refresh, the DLQ gauge + error
hook in the Celery failure handler, and traceparent propagation through
an eager task.
"""

import re
import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from apps.worker import celery_app as celery_app_module
from apps.worker import processing_tasks
from backend.infrastructure.config import Settings
from backend.infrastructure.observability import (
    attach_span_exporter,
    get_tracer,
    increment_dlq_depth,
    record_provider_cost_usd,
    refresh_ops_metrics,
    render_metrics,
    report_error,
    setup_tracing,
)

pytestmark = pytest.mark.unit


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def _metric_value(name: str) -> float:
    body, _content_type = render_metrics()
    match = re.search(rf"^{re.escape(name)} ([0-9.eE+-]+)$", body.decode(), re.MULTILINE)
    assert match is not None, f"metric {name} not rendered"
    return float(match.group(1))


@pytest.fixture(scope="module")
def tracing() -> InMemorySpanExporter:
    setup_tracing(_settings())
    exporter = InMemorySpanExporter()
    attach_span_exporter(exporter)
    return exporter


def test_ops_metrics_registered_on_registry() -> None:
    body, content_type = render_metrics()
    text_out = body.decode()
    assert "text/plain" in content_type
    for name in (
        "ledgerops_dlq_depth",
        "ledgerops_processing_runs_queued",
        "ledgerops_processing_runs_running",
        "ledgerops_provider_cost_usd_total",
    ):
        assert name in text_out
        assert _metric_value(name) >= 0


def test_settings_kill_switch_and_log_retention_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings()
    assert settings.processing_paused is False
    assert settings.log_retention_days == 30

    monkeypatch.setenv("PROCESSING_PAUSED", "true")
    monkeypatch.setenv("LOG_RETENTION_DAYS", "45")
    from_env = Settings(_env_file=None)
    assert from_env.processing_paused is True
    assert from_env.log_retention_days == 45


def _ops_engine(*, dlq: int, queued: int, running: int, succeeded: int = 0) -> Any:
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE dead_letter_tasks (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE processing_runs (id INTEGER PRIMARY KEY, status TEXT)"))
        for _ in range(dlq):
            conn.execute(text("INSERT INTO dead_letter_tasks DEFAULT VALUES"))
        for status, count in (("QUEUED", queued), ("RUNNING", running), ("SUCCEEDED", succeeded)):
            for _ in range(count):
                conn.execute(
                    text("INSERT INTO processing_runs (status) VALUES (:s)"), {"s": status}
                )
    return engine


def test_refresh_ops_metrics_from_engine() -> None:
    engine = _ops_engine(dlq=2, queued=3, running=1, succeeded=1)
    try:
        counts = refresh_ops_metrics(engine)
        assert counts == {
            "dlq_depth": 2.0,
            "processing_runs_queued": 3.0,
            "processing_runs_running": 1.0,
        }
        assert _metric_value("ledgerops_dlq_depth") == 2.0
        assert _metric_value("ledgerops_processing_runs_queued") == 3.0
        assert _metric_value("ledgerops_processing_runs_running") == 1.0

        with engine.begin() as conn:
            conn.execute(text("INSERT INTO processing_runs (status) VALUES ('QUEUED')"))
        refreshed = refresh_ops_metrics(engine)
        assert refreshed["processing_runs_queued"] == 4.0
        assert _metric_value("ledgerops_processing_runs_queued") == 4.0
    finally:
        engine.dispose()


def test_refresh_ops_metrics_from_session_factory() -> None:
    engine = _ops_engine(dlq=1, queued=0, running=2)
    try:
        factory = sessionmaker(bind=engine)
        counts = refresh_ops_metrics(factory)
        assert counts["dlq_depth"] == 1.0
        assert counts["processing_runs_running"] == 2.0
        # A zero-argument callable returning an engine works too.
        counts = refresh_ops_metrics(lambda: engine)
        assert counts["processing_runs_queued"] == 0.0
    finally:
        engine.dispose()


def test_refresh_ops_metrics_failure_is_best_effort() -> None:
    engine = create_engine("sqlite://")  # no ops tables at all
    try:
        counts = refresh_ops_metrics(engine)
        assert set(counts) == {
            "dlq_depth",
            "processing_runs_queued",
            "processing_runs_running",
        }
        # Unsupported sources are swallowed as well; never raises on scrape.
        refresh_ops_metrics(object())  # type: ignore[arg-type]
    finally:
        engine.dispose()


def test_increment_dlq_depth() -> None:
    before = _metric_value("ledgerops_dlq_depth")
    increment_dlq_depth()
    increment_dlq_depth(2.0)
    assert _metric_value("ledgerops_dlq_depth") == before + 3.0


def test_provider_cost_counter_and_bad_values() -> None:
    before = _metric_value("ledgerops_provider_cost_usd_total")
    record_provider_cost_usd(Decimal("0.25"))
    record_provider_cost_usd(0.5)
    record_provider_cost_usd("0.25")
    record_provider_cost_usd(None)
    record_provider_cost_usd("not-a-number")
    record_provider_cost_usd(-1.0)
    record_provider_cost_usd(float("nan"))
    record_provider_cost_usd(True)
    record_provider_cost_usd(object())
    assert _metric_value("ledgerops_provider_cost_usd_total") == pytest.approx(before + 1.0)


def test_record_provider_calls_feeds_cost_counter() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE provider_calls ("
                    " tenant_id TEXT, run_id TEXT, operation TEXT, provider TEXT,"
                    " requested_model TEXT, served_model TEXT, prompt_version TEXT,"
                    " schema_version TEXT, tokens_in INTEGER, tokens_out INTEGER,"
                    " cost_usd NUMERIC, latency_ms INTEGER, attempts INTEGER,"
                    " claim_generation INTEGER, status TEXT, error_type TEXT)"
                )
            )
        before = _metric_value("ledgerops_provider_cost_usd_total")
        processing_tasks._record_provider_calls(
            engine,
            tenant_id=uuid.uuid4(),
            run_id=str(uuid.uuid4()),
            stats=[
                {"operation": "CLASSIFY", "provider": "stub", "cost_usd": Decimal("0.10")},
                {"operation": "EXTRACT", "provider": "stub", "cost_usd": Decimal("0.20")},
                {"operation": "CLASSIFY", "provider": "stub"},
            ],
        )
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT count(*) FROM provider_calls")).scalar_one()
        assert rows == 3
        assert _metric_value("ledgerops_provider_cost_usd_total") == pytest.approx(before + 0.30)
    finally:
        engine.dispose()


def test_dlq_failure_handler_increments_gauge_and_reports_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def _fake_record_dead_letter(**kwargs: Any) -> bool:
        captured.update(kwargs)
        return True

    reported: list[tuple[BaseException | None, str | None]] = []

    def _fake_report_error(exc: BaseException | None = None, *, context: str | None = None) -> None:
        reported.append((exc, context))

    monkeypatch.setattr("apps.worker.dlq.record_dead_letter", _fake_record_dead_letter)
    monkeypatch.setattr(celery_app_module, "report_error", _fake_report_error)

    tenant_id = str(uuid.uuid4())
    fake_task = SimpleNamespace(
        name="ledgerops.test.poison",
        max_retries=0,
        request=SimpleNamespace(
            retries=0,
            headers={"x-correlation-id": "corr-ops", "x-tenant-id": tenant_id},
            args=(),
            kwargs={},
        ),
    )
    failure = RuntimeError("boom")
    before = _metric_value("ledgerops_dlq_depth")
    celery_app_module._on_task_failure(
        sender=fake_task,
        task_id="task-ops-1",
        exception=failure,
        args=[],
        kwargs={"tenant_id": tenant_id},
    )

    assert captured["task_name"] == "ledgerops.test.poison"
    assert captured["attempts"] == 1
    assert captured["exception"] is failure
    assert _metric_value("ledgerops_dlq_depth") == before + 1.0
    assert reported == [(failure, "dlq")]


def test_report_error_hook_never_raises() -> None:
    assert report_error(RuntimeError("x")) is None
    assert report_error(None) is None
    assert report_error() is None


def test_kill_switch_at_task_entry_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    disposed: list[bool] = []

    class _StubEngine:
        def dispose(self) -> None:
            disposed.append(True)

    stub_engine = _StubEngine()
    claimed: list[tuple[Any, Any]] = []

    def _fake_mark(engine: Any, **kwargs: Any) -> dict[str, Any]:
        claimed.append((engine, kwargs))
        return {"already_finished": True, "status": "SUCCEEDED"}

    monkeypatch.setattr(processing_tasks, "_owner_engine", lambda: stub_engine)
    monkeypatch.setattr(processing_tasks, "_mark_run_running", _fake_mark)
    task = celery_app_module.app.tasks["ledgerops.documents.classify_and_extract"]
    document_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())

    paused_settings = _settings(processing_paused=True)
    monkeypatch.setattr(processing_tasks, "get_settings", lambda: paused_settings)
    result = task.run(document_id=document_id, run_id=run_id, tenant_id=str(uuid.uuid4()))
    assert result == {"paused": True}
    assert claimed == [], "paused delivery must not claim the run"

    # Unpaused, the same entry proceeds into the claim path.
    monkeypatch.setattr(processing_tasks, "get_settings", lambda: _settings())
    resumed = task.run(document_id=document_id, run_id=run_id, tenant_id=str(uuid.uuid4()))
    assert resumed == {"already_finished": True, "status": "SUCCEEDED"}
    assert len(claimed) == 1
    assert disposed == [True, True]


def test_traceparent_propagates_through_eager_task(tracing: InMemorySpanExporter) -> None:
    from apps.worker.tasks import ping

    previous = celery_app_module.app.conf.task_always_eager
    celery_app_module.app.conf.task_always_eager = True
    try:
        with get_tracer("test-ops").start_as_current_span("producer") as producer_span:
            producer_trace_id = format(producer_span.get_span_context().trace_id, "032x")
            result = ping.apply_async().get(timeout=5)
    finally:
        celery_app_module.app.conf.task_always_eager = previous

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
