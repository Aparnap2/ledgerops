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
    inject_headers,
    setup_tracing,
)

logger = structlog.get_logger(__name__)

# task_id -> (span, attach token) for spans started in task_prerun.
_active_spans: dict[str, tuple[Span, Any]] = {}


class TracedTask(Task):  # type: ignore[misc]  # celery ships no stubs
    """Base task that stamps W3C trace-context onto outgoing task headers."""

    abstract = True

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
        options["headers"] = inject_headers(options.get("headers") or {})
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
        broker_connection_retry_on_startup=True,
        task_acks_on_failure_or_timeout=False,
    )
    return celery_app


app = _make_app()


@worker_ready.connect(weak=False)
def _on_worker_ready(**_kwargs: Any) -> None:
    settings = get_settings()
    configure_logging(settings)
    setup_tracing(settings)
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
        structlog.contextvars.bind_contextvars(
            trace_id=format(span.get_span_context().trace_id, "032x"),
            span_id=format(span.get_span_context().span_id, "016x"),
        )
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
    **_kw: Any,
) -> None:
    if task_id and task_id in _active_spans and exception is not None:
        span = _active_spans[task_id][0]
        span.record_exception(exception)
        span.set_status(Status(StatusCode.ERROR, str(exception)))
    logger.error(
        "celery.task.failed",
        task_name=getattr(task, "name", None),
        task_id=task_id,
        exception_type=type(exception).__name__ if exception else None,
        exc_info=exception is not None,
    )


@task_retry.connect(weak=False)
def _on_task_retry(
    sender: Any = None,
    task_id: str | None = None,
    task: Any = None,
    request: Any = None,
    **_kw: Any,
) -> None:
    logger.warning(
        "celery.task.retry",
        task_name=getattr(task, "name", None),
        task_id=task_id,
        retries=getattr(request, "retries", None),
    )


# Register built-in tasks (ping) on import.
from apps.worker import tasks as _tasks  # noqa: E402,F401
