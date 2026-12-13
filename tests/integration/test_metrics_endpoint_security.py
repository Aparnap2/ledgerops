"""Deployment-level /metrics token-gate verification (Stage 2).

Builds the real API app via ``create_app(settings_copy)`` (the
``test_openrouter_pipeline._client`` pattern: ``configure_engine`` /
``dispose_engine`` around an ``ASGITransport`` client) with
``METRICS_TOKEN`` set, and proves the ``MetricsMiddleware`` gate runs
*before* the unauthenticated-by-design ``/metrics`` endpoint in
``apps/api/main.py``: unauthenticated/wrong-token scrapes get a bare
401 with no metric leakage, correct scrapes get the registry, and the
gate stays scoped to ``/metrics`` only (``/health`` stays open).

Two settings seams are wired, both required: FastAPI routes resolve
settings via ``Depends(get_settings)`` (dependency override, like the
pipeline tests), but ``MetricsMiddleware._configured_metrics_token``
calls ``get_settings()`` imported into
``backend.infrastructure.observability`` directly, so that module
attribute is patched to the same settings copy (the seam the unit
tests in ``test_metrics_token.py`` use).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy.engine import URL
from tests.support import app_async_url

from apps.api.main import create_app
from backend.infrastructure import observability
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import configure_engine, dispose_engine

pytestmark = pytest.mark.integration

_TOKEN_VALUE = "test-metrics-token-value"
_WRONG_TOKEN_VALUE = "not-the-metrics-token"


@asynccontextmanager
async def _client(
    test_database_url: URL,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    metrics_token: SecretStr | None,
) -> AsyncIterator[AsyncClient]:
    settings = get_settings().model_copy(
        update={
            "database_url": app_async_url(test_database_url).render_as_string(hide_password=False),
            "database_url_sync": test_database_url.render_as_string(hide_password=False),
            "local_storage_root": str(tmp_path / "storage"),
            "metrics_token": metrics_token,
        }
    )

    def _settings_override() -> Settings:
        return settings

    configure_engine(settings.database_url)
    app = create_app(settings)
    app.dependency_overrides[get_settings] = _settings_override
    # MetricsMiddleware reads the configured token via a direct
    # get_settings() call in the observability module (not through
    # FastAPI Depends), so the dependency override alone cannot reach
    # it; patch that seam to the same settings copy.
    monkeypatch.setattr(observability, "get_settings", lambda: settings)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://api.local",
        ) as client:
            yield client
    finally:
        await dispose_engine()


@pytest.fixture()
async def metrics_client(
    test_database_url: URL, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    """API client with METRICS_TOKEN configured."""
    async with _client(
        test_database_url,
        tmp_path,
        monkeypatch,
        metrics_token=SecretStr(_TOKEN_VALUE),
    ) as client:
        yield client


@pytest.fixture()
async def open_metrics_client(
    test_database_url: URL, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    """API client with METRICS_TOKEN unset (local-development default)."""
    async with _client(
        test_database_url,
        tmp_path,
        monkeypatch,
        metrics_token=None,
    ) as client:
        yield client


def _assert_unauthorized_without_leakage(response: Response) -> None:
    assert response.status_code == 401, response.text
    assert response.json() == {"error": "unauthorized"}
    # The middleware answered before the endpoint: no registry content
    # may leak into the rejection body.
    assert "ledgerops_" not in response.text


async def test_metrics_without_headers_is_401_without_leakage(
    metrics_client: AsyncClient,
) -> None:
    response = await metrics_client.get("/metrics")
    _assert_unauthorized_without_leakage(response)


async def test_metrics_wrong_bearer_is_401_without_leakage(
    metrics_client: AsyncClient,
) -> None:
    response = await metrics_client.get(
        "/metrics", headers={"Authorization": f"Bearer {_WRONG_TOKEN_VALUE}"}
    )
    _assert_unauthorized_without_leakage(response)


async def test_metrics_wrong_x_metrics_token_is_401_without_leakage(
    metrics_client: AsyncClient,
) -> None:
    response = await metrics_client.get("/metrics", headers={"X-Metrics-Token": _WRONG_TOKEN_VALUE})
    _assert_unauthorized_without_leakage(response)


async def test_metrics_correct_bearer_is_200_with_registry(
    metrics_client: AsyncClient,
) -> None:
    response = await metrics_client.get(
        "/metrics", headers={"Authorization": f"Bearer {_TOKEN_VALUE}"}
    )
    assert response.status_code == 200, response.text
    assert "ledgerops_dlq_depth" in response.text


async def test_metrics_correct_x_metrics_token_is_200(
    metrics_client: AsyncClient,
) -> None:
    response = await metrics_client.get("/metrics", headers={"X-Metrics-Token": _TOKEN_VALUE})
    assert response.status_code == 200, response.text


async def test_health_without_token_is_200_gate_scoped_to_metrics(
    metrics_client: AsyncClient,
) -> None:
    response = await metrics_client.get("/health")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ok"}


async def test_metrics_open_when_token_unconfigured(
    open_metrics_client: AsyncClient,
) -> None:
    response = await open_metrics_client.get("/metrics")
    assert response.status_code == 200, response.text
    assert "ledgerops_dlq_depth" in response.text
