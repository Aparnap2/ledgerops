"""LedgerOps API entrypoint."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from apps.api.errors import register_error_handlers
from apps.api.middleware.request_context import RequestContextMiddleware
from backend.infrastructure.cache import check_redis, close_redis
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import check_database, dispose_engine
from backend.infrastructure.logging import configure_logging

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield
    await dispose_engine()
    await close_redis()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    configure_logging(resolved)

    app = FastAPI(
        title="LedgerOps API",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)

    @app.get("/health", tags=["ops"])
    async def health() -> dict[str, str]:
        """Liveness probe: the process is accepting requests."""
        return {"status": "ok"}

    @app.get("/ready", tags=["ops"])
    async def ready() -> JSONResponse:
        """Readiness probe: required dependencies are reachable."""
        probes: tuple[tuple[str, Callable[[], Awaitable[None]]], ...] = (
            ("database", check_database),
            ("redis", check_redis),
        )
        checks: dict[str, str] = {}
        healthy = True

        for name, probe in probes:
            try:
                await probe()
            except Exception as exc:
                healthy = False
                checks[name] = "error"
                logger.warning(
                    "readiness_check_failed",
                    component=name,
                    error_type=type(exc).__name__,
                )
            else:
                checks[name] = "ok"

        return JSONResponse(
            status_code=200 if healthy else 503,
            content={"status": "ok" if healthy else "unavailable", "checks": checks},
        )

    return app


app = create_app()
