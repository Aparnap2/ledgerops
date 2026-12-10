"""Gmail Pub/Sub push notification endpoint.

Notification-only contract: the payload identifies changed messages; the
worker fetches content via the adapter. Authentication is per-connection:
``X-Connection-Id`` resolves the trusted connection record and
``X-Webhook-Secret`` is verified against its stored hash. No tenant
identity is ever taken from the payload.
"""

import base64
import binascii
import hashlib
import json
import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from apps.api.auth.dependencies import DbSession
from apps.api.schemas.integrations import NotificationAckOut
from backend.application.services import integrations as integration_service
from backend.infrastructure.errors import AppError

router = APIRouter(prefix="/api/integrations", tags=["integrations"])


def _decode_pubsub_data(raw: dict[str, Any]) -> dict[str, Any]:
    message = raw.get("message")
    if not isinstance(message, dict):
        raise AppError("VALIDATION_ERROR", "Expected Pub/Sub push envelope.", status_code=422)
    data = message.get("data")
    if not isinstance(data, str) or not data:
        raise AppError("VALIDATION_ERROR", "Missing Pub/Sub message data.", status_code=422)
    try:
        decoded = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        parsed = json.loads(decoded)
    except (binascii.Error, ValueError) as exc:
        raise AppError(
            "VALIDATION_ERROR", "Invalid Pub/Sub message data.", status_code=422
        ) from exc
    if not isinstance(parsed, dict):
        raise AppError("VALIDATION_ERROR", "Notification data must be an object.", status_code=422)
    return parsed


@router.post("/gmail/notifications", status_code=202)
async def gmail_notifications(
    request: Request,
    session: DbSession,
) -> JSONResponse:
    connection_header = request.headers.get("X-Connection-Id", "")
    secret = request.headers.get("X-Webhook-Secret", "")
    try:
        connection_id = uuid.UUID(connection_header)
    except ValueError as exc:
        raise AppError(
            "WEBHOOK_UNAUTHORIZED", "Missing connection identity.", status_code=401
        ) from exc

    connection = await integration_service.resolve_connection(session, connection_id)
    if connection["status"] != "ACTIVE":
        raise AppError("WEBHOOK_UNAUTHORIZED", "Connection is not active.", status_code=401)
    expected_hash = connection.get("webhook_secret_hash")
    provided_hash = hashlib.sha256(secret.encode()).hexdigest() if secret else ""
    if not expected_hash or not secrets.compare_digest(provided_hash, str(expected_hash)):
        raise AppError("WEBHOOK_UNAUTHORIZED", "Invalid webhook secret.", status_code=401)

    try:
        raw = await request.json()
    except ValueError as exc:
        raise AppError("VALIDATION_ERROR", "Request body must be JSON.", status_code=422) from exc
    if not isinstance(raw, dict):
        raise AppError("VALIDATION_ERROR", "Request body must be a JSON object.", status_code=422)

    raw_message = raw.get("message")
    message: dict[str, Any] = raw_message if isinstance(raw_message, dict) else {}
    provider_event_id = str(message.get("messageId") or raw.get("id") or "")
    if not provider_event_id:
        raise AppError("VALIDATION_ERROR", "Missing Pub/Sub messageId.", status_code=422)

    data = _decode_pubsub_data(raw)
    message_ids = [
        str(m["id"]) for m in data.get("messages", []) if isinstance(m, dict) and m.get("id")
    ]
    history_id = data.get("historyId")
    if not message_ids:
        if not history_id:
            raise AppError(
                "VALIDATION_ERROR",
                "Notification carries neither messages nor historyId.",
                status_code=422,
            )
        # History-only shape (real Gmail push): the worker resolves the
        # changed messages via history at processing time.
        message_ids = [f"history:{history_id}"]

    counts = await integration_service.handle_notifications(
        session,
        connection_id=connection_id,
        tenant_id=connection["tenant_id"],
        provider_event_id=provider_event_id,
        provider_message_ids=message_ids,
    )
    out = NotificationAckOut(received=counts["received"], duplicates=counts["duplicates"])
    return JSONResponse(status_code=202, content=out.model_dump(mode="json"))
