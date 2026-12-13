"""Celery application with trace propagation and lifecycle logging.

Foundation for the M1 queue work:

* ``TracedTask.apply_async`` injects W3C trace-context into task headers
  (see ``backend.infrastructure.observability.inject_headers``).
* ``task_prerun`` extracts that context, starts a span for the task and
  attaches it (plus structlog trace ids) for the task's duration;
  ``task_postrun`` ends the span. Failures record the exception on the span.
* Worker signals emit structured lifecycle logs (started/completed/failed/
  retry) with task name + id, carrying the task's trace/span ids.
* ``worker_ready`` configures logging + tracing for the process.
"""

from __future__ import annotations

from typing import Any

import structlog
from celery import Celery, Task
from celery.signals import (
    task_failure,
    task_postrun,
    task_prerun,
    task_retry,
    worker_ready,
)
from opentelemetry import context as context_api
from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from backend.infrastructure.config import get_settings
from backend.infrastructure.logging import configure_logging
from backend.infrastructure.observability import (
    extract_context,
    get_tracer,
    increment_dlq_depth,
    inject_headers,
    report_error,
    setup_tracing,
    start_worker_metrics_server,
)

logger = structlog.get_logger(__name__)

# task_id -> (span, attach token) for spans started in task_prerun.
_active_spans: dict[str, tuple[Span, Any]] = {}


class TracedTask(Task):  # type: ignore[misc]  # celery ships no stubs
    """Base task: trace/correlation headers out, bounded retries, DLQ on exhaustion."""

    abstract = True

    # Retry policy (T-1.4): 3 retries with exponential backoff + jitter.
    # The failure handler dead-letters only after the final attempt.
    autoretry_for = (Exception,)
    max_retries = 3
    retry_backoff = True
    retry_backoff_max = 60
    retry_jitter = True
    acks_late = True
    reject_on_worker_lost = True
    soft_time_limit = 300
    time_limit = 360

    def apply_async(
        self,
        args: Any = None,
        kwargs: Any = None,
        task_id: Any = None,
        producer: Any = None,
        link: Any = None,
        link_error: Any = None,
        shadow: Any = None,
        **options: Any,
    ) -> Any:
        headers = inject_headers(options.get("headers") or {})
        correlation_id = structlog.contextvars.get_contextvars().get("correlation_id")
        if isinstance(correlation_id, str) and correlation_id:
            headers.setdefault("x-correlation-id", correlation_id)
        task_kwargs = kwargs if isinstance(kwargs, dict) else {}
        tenant_id = task_kwargs.get("tenant_id")
        if tenant_id is not None:
            headers.setdefault("x-tenant-id", str(tenant_id))
        options["headers"] = headers
        return super().apply_async(
            args=args,
            kwargs=kwargs,
            task_id=task_id,
            producer=producer,
            link=link,
            link_error=link_error,
            shadow=shadow,
            **options,
        )


def _make_app() -> Celery:
    settings = get_settings()
    celery_app = Celery(
        "ledgerops",
        broker=settings.redis_url,
        backend=settings.redis_url,
    )
    celery_app.Task = TracedTask
    celery_app.conf.update(
        task_default_queue="ledgerops",
        task_track_started=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_soft_time_limit=300,
        task_time_limit=360,
        broker_connection_retry_on_startup=True,
        task_acks_on_failure_or_timeout=False,
        beat_schedule={
            "ledgerops-outbox-relay": {
                "task": "ledgerops.outbox.relay",
                "schedule": 5.0,
            },
            "ledgerops-integrations-reconcile": {
                "task": "ledgerops.integrations.reconcile",
                "schedule": 86400.0,
            },
            "ledgerops-integrations-renew": {
                "task": "ledgerops.integrations.renew_subscriptions",
                "schedule": 86400.0,
            },
        },
    )
    return celery_app


app = _make_app()


@worker_ready.connect(weak=False)
def _on_worker_ready(**_kwargs: Any) -> None:
    settings = get_settings()
    configure_logging(settings)
    setup_tracing(settings)
    if settings.worker_metrics_port > 0:
        # Worker's own Prometheus endpoint: the provider-cost counter and
        # DLQ increments live in this process's registry, invisible to the
        # API scrape. Best-effort — never blocks or fails worker start.
        start_worker_metrics_server(settings.worker_metrics_port)
    logger.info("celery.worker.ready", queue=app.conf.task_default_queue)


@task_prerun.connect(weak=False)
def _on_task_prerun(
    sender: Any = None, task_id: str | None = None, task: Any = None, **_kw: Any
) -> None:
    headers = getattr(getattr(task, "request", None), "headers", None) or {}
    tracer = get_tracer("ledgerops.worker")
    span = tracer.start_span(
        f"celery.{getattr(task, 'name', 'task')}",
        context=extract_context(headers) if headers else None,
    )
    span.set_attribute("messaging.system", "celery")
    span.set_attribute("messaging.task.name", getattr(task, "name", ""))
    if task_id:
        span.set_attribute("messaging.task.id", task_id)
        token = context_api.attach(trace.set_span_in_context(span))
        _active_spans[task_id] = (span, token)
        bindings: dict[str, str] = {
            "trace_id": format(span.get_span_context().trace_id, "032x"),
            "span_id": format(span.get_span_context().span_id, "016x"),
        }
        header_correlation = headers.get("x-correlation-id") if isinstance(headers, dict) else None
        if isinstance(header_correlation, str) and header_correlation:
            bindings["correlation_id"] = header_correlation
        structlog.contextvars.bind_contextvars(**bindings)
    logger.info(
        "celery.task.started",
        task_name=getattr(task, "name", None),
        task_id=task_id,
    )


@task_postrun.connect(weak=False)
def _on_task_postrun(
    sender: Any = None,
    task_id: str | None = None,
    task: Any = None,
    state: str | None = None,
    retval: Any = None,
    **_kw: Any,
) -> None:
    logger.info(
        "celery.task.completed",
        task_name=getattr(task, "name", None),
        task_id=task_id,
        state=state,
    )
    if task_id:
        active = _active_spans.pop(task_id, None)
        if active is not None:
            span, token = active
            structlog.contextvars.clear_contextvars()
            context_api.detach(token)
            span.end()


@task_failure.connect(weak=False)
def _on_task_failure(
    sender: Any = None,
    task_id: str | None = None,
    task: Any = None,
    exception: BaseException | None = None,
    args: Any = None,
    kwargs: Any = None,
    **_kw: Any,
) -> None:
    # task_failure passes the task as `sender`, not as a `task` kwarg.
    task_obj = task if task is not None else sender
    if task_id is None and task_obj is not None:
        task_id = getattr(getattr(task_obj, "request", None), "id", None)
    if task_id and task_id in _active_spans and exception is not None:
        span = _active_spans[task_id][0]
        span.record_exception(exception)
        span.set_status(Status(StatusCode.ERROR, str(exception)))
    logger.error(
        "celery.task.failed",
        task_name=getattr(task_obj, "name", None),
        task_id=task_id,
        exception_type=type(exception).__name__ if exception else None,
        exc_info=exception is not None,
    )

    # Dead-letter only once retries are exhausted (not per-attempt failures).
    task = task_obj
    request = getattr(task, "request", None)
    retries = int(getattr(request, "retries", 0) or 0)
    max_retries = int(getattr(task, "max_retries", 3) or 0)
    if retries < max_retries:
        return
    from apps.worker.dlq import record_dead_letter

    headers = getattr(request, "headers", None) or {}
    task_kwargs = kwargs if isinstance(kwargs, dict) else {}
    tenant_id = headers.get("x-tenant-id") or task_kwargs.get("tenant_id")
    trace_id: str | None = None
    if task_id and task_id in _active_spans:
        trace_id = format(_active_spans[task_id][0].get_span_context().trace_id, "032x")
    written = record_dead_letter(
        tenant_id=str(tenant_id) if tenant_id is not None else None,
        task_name=str(getattr(task, "name", "unknown")),
        celery_task_id=str(task_id or ""),
        correlation_id=headers.get("x-correlation-id")
        or structlog.contextvars.get_contextvars().get("correlation_id"),
        trace_id=trace_id,
        args=args if args is not None else getattr(request, "args", None),
        kwargs=task_kwargs or getattr(request, "kwargs", None),
        exception=exception,
        attempts=retries + 1,
    )
    # Ops hooks (T-6.3): count the dead-lettered task and notify the
    # error-tracking extension point. Both are best-effort and must never
    # mask the original failure path.
    if written:
        try:
            increment_dlq_depth()
        except Exception:  # metrics are best-effort by design
            logger.warning("celery.dlq_depth_inc_failed", exc_info=True)
    try:
        report_error(exception, context="dlq")
    except Exception:  # the hook documents never-raise; belt and braces
        logger.warning("celery.dlq_report_error_failed", exc_info=True)


@task_retry.connect(weak=False)
def _on_task_retry(
    sender: Any = None,
    task_id: str | None = None,
    task: Any = None,
    request: Any = None,
    **_kw: Any,
) -> None:
    task_obj = task if task is not None else sender
    logger.warning(
        "celery.task.retry",
        task_name=getattr(task_obj, "name", None),
        task_id=task_id or getattr(request, "id", None),
        retries=getattr(request, "retries", None),
    )


# Register built-in tasks (ping) on import.
from apps.worker import document_tasks as _document_tasks  # noqa: E402,F401
from apps.worker import email_tasks as _email_tasks  # noqa: E402,F401
from apps.worker import integration_tasks as _integration_tasks  # noqa: E402,F401
from apps.worker import outbox_tasks as _outbox_tasks  # noqa: E402,F401
from apps.worker import processing_tasks as _processing_tasks  # noqa: E402,F401
from apps.worker import tasks as _tasks  # noqa: E402,F401
