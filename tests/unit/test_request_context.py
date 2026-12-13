import uuid

import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app

pytestmark = pytest.mark.unit


def test_incoming_ids_are_echoed() -> None:
    with TestClient(create_app()) as client:
        response = client.get(
            "/health",
            headers={"X-Request-ID": "req-123", "X-Correlation-ID": "corr-456"},
        )

    assert response.headers["x-request-id"] == "req-123"
    assert response.headers["x-correlation-id"] == "corr-456"


def test_ids_are_generated_when_absent() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/health")

    request_id = response.headers["x-request-id"]
    assert uuid.UUID(request_id)
    assert response.headers["x-correlation-id"] == request_id


def test_unsafe_ids_are_replaced() -> None:
    unsafe = "a" * 200

    with TestClient(create_app()) as client:
        response = client.get("/health", headers={"X-Request-ID": unsafe})

    assert response.headers["x-request-id"] != unsafe
    assert uuid.UUID(response.headers["x-request-id"])
