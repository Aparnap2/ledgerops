"""API observability: spans on requests, /metrics series, readiness semantics."""

import pytest
from httpx import AsyncClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from backend.infrastructure.observability import attach_span_exporter

pytestmark = pytest.mark.integration


@pytest.fixture()
def span_exporter() -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    attach_span_exporter(exporter)
    return exporter


async def test_health_request_creates_a_span(
    api_client: AsyncClient, span_exporter: InMemorySpanExporter
) -> None:
    response = await api_client.get("/health")
    assert response.status_code == 200

    spans = span_exporter.get_finished_spans()
    health_spans = [span for span in spans if span.name == "GET /health"]
    assert health_spans, [span.name for span in spans]
    assert health_spans[0].resource.attributes["service.name"] == "ledgerops-api"


async def test_metrics_endpoint_exposes_prometheus_series(api_client: AsyncClient) -> None:
    assert (await api_client.get("/health")).status_code == 200

    response = await api_client.get("/metrics")

    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    body = response.text
    assert "ledgerops_http_requests_total" in body
    assert 'route="/health"' in body
    assert 'service="ledgerops-api"' in body
    assert "ledgerops_http_request_duration_seconds" in body
    assert "ledgerops_db_pool_size" in body


async def test_ready_reports_unavailable_when_a_dependency_fails(
    api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _boom() -> None:
        raise RuntimeError("database is down")

    monkeypatch.setattr("apps.api.main.check_database", _boom)

    response = await api_client.get("/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["checks"]["database"] == "error"
    assert body["checks"]["redis"] == "ok"

    # Liveness stays up: the process itself is healthy.
    assert (await api_client.get("/health")).status_code == 200
