"""Built-in worker tasks. M1 replaces this skeleton with real document jobs."""

from celery import current_task
from opentelemetry import trace

from apps.worker.celery_app import app


@app.task(name="ledgerops.health.ping")
def ping() -> dict[str, str]:
    """Liveness probe task; reports the trace it executed under."""
    span_context = trace.get_current_span().get_span_context()
    return {
        "status": "pong",
        "trace_id": format(span_context.trace_id, "032x") if span_context.is_valid else "",
        "task_id": str(current_task.request.id or ""),
    }
