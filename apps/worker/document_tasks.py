"""Document intake consumer: first hop of the processing pipeline.

Registered for the ``document.uploaded`` outbox event. Idempotent via
``processed_events``: the claim and the audit row commit together, so a
redelivered event produces no second effect. After the audit insert it
chains ``ledgerops.documents.classify_and_extract`` (T-2.3) for the
document's latest QUEUED processing run, when one exists.
"""

import json
from typing import Any

import structlog
from sqlalchemy import create_engine, text

from apps.worker.celery_app import app
from apps.worker.dlq import resolve_sync_app_url
from apps.worker.outbox_tasks import register_route

logger = structlog.get_logger(__name__)


@app.task(name="ledgerops.documents.process_intake")
def process_intake(event: dict[str, Any]) -> dict[str, Any]:
    tenant_id = str(event["tenant_id"])
    event_id = str(event["event_id"])
    document_id = str(event["aggregate_id"])
    engine = create_engine(resolve_sync_app_url())
    try:
        with engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
                {"tenant_id": tenant_id},
            )
            claimed = conn.execute(
                text(
                    "INSERT INTO processed_events (event_id, tenant_id) "
                    "VALUES (:event_id, :tenant_id) "
                    "ON CONFLICT (event_id) DO NOTHING RETURNING event_id"
                ),
                {"event_id": event_id, "tenant_id": tenant_id},
            ).first()
            if claimed is None:
                logger.info(
                    "document.intake_duplicate_delivery",
                    event_id=event_id,
                    document_id=document_id,
                )
                return {"duplicate": True}
            payload = event.get("payload") or {}
            conn.execute(
                text(
                    "INSERT INTO audit_events "
                    "(tenant_id, actor_type, action, resource_type, resource_id, after_data, "
                    " correlation_id) "
                    "VALUES (:tenant_id, 'SYSTEM', 'document.intake_started', 'document', "
                    " :document_id, CAST(:after AS jsonb), :correlation_id)"
                ),
                {
                    "tenant_id": tenant_id,
                    "document_id": document_id,
                    "after": json.dumps(
                        {
                            "event_id": event_id,
                            "sha256": payload.get("sha256"),
                            "mime_type": payload.get("mime_type"),
                        }
                    ),
                    "correlation_id": event.get("correlation_id"),
                },
            )
            run_row = conn.execute(
                text(
                    "SELECT id FROM processing_runs WHERE tenant_id = :tenant_id "
                    "AND document_id = :document_id AND status = 'QUEUED' "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"tenant_id": tenant_id, "document_id": document_id},
            ).first()
            if run_row is not None:
                headers: dict[str, str] = {"x-tenant-id": tenant_id}
                correlation_id = event.get("correlation_id")
                if isinstance(correlation_id, str) and correlation_id:
                    headers["x-correlation-id"] = correlation_id
                classify_task = app.tasks.get("ledgerops.documents.classify_and_extract")
                if classify_task is not None:
                    classify_task.apply_async(
                        kwargs={
                            "document_id": document_id,
                            "run_id": str(run_row[0]),
                            "tenant_id": tenant_id,
                        },
                        headers=headers,
                    )
                else:
                    logger.warning(
                        "document.classify_task_unregistered",
                        document_id=document_id,
                        tenant_id=tenant_id,
                    )
    finally:
        engine.dispose()

    logger.info(
        "document.intake_started",
        event_id=event_id,
        document_id=document_id,
        tenant_id=tenant_id,
    )
    return {"processed": True}


register_route("document.uploaded", "ledgerops.documents.process_intake")
register_route("document.reprocess_requested", "ledgerops.documents.process_intake")
