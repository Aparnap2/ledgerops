"""Outbox relay Celery task and event routing registry.

Document pipeline tasks register their event types here (T-1.3+); until a
route exists the relay dead-letters the event visibly instead of dropping it.
"""

from celery import current_task

from apps.worker.celery_app import app
from backend.application.services.outbox_relay import (
    RelayEvent,
    headers_for,
    payload_for,
    relay_once,
)
from backend.infrastructure.config import get_settings

EVENT_ROUTES: dict[str, str] = {}


def register_route(event_type: str, task_name: str) -> None:
    EVENT_ROUTES[event_type] = task_name


def _publish(event: RelayEvent) -> None:
    # Flatten the event payload into the delivery so consumers receive
    # receipt_id / provider_message_id at the top level.
    delivery = {**dict(payload_for(event)), **event.payload}
    task_name = EVENT_ROUTES[event.event_type]
    task = app.tasks.get(task_name)
    if task is not None:
        # apply_async (unlike send_task) honors task_always_eager, which the
        # integration tests rely on; in production both hit the broker.
        task.apply_async(kwargs={"event": delivery}, headers=headers_for(event))
    else:
        app.send_task(task_name, kwargs={"event": delivery}, headers=headers_for(event))


@app.task(name="ledgerops.outbox.relay")
def relay_tick() -> dict[str, int]:
    worker_id = f"celery-{current_task.request.id or 'relay'}"
    return relay_once(
        get_settings().database_url_sync,
        _publish,
        worker_id=worker_id,
        known_event_types=set(EVENT_ROUTES),
    )
