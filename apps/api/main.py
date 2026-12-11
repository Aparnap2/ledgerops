"""LedgerOps API entrypoint."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from apps.api.errors import register_error_handlers
from apps.api.middleware.csrf import OriginGuardMiddleware
from apps.api.middleware.request_context import RequestContextMiddleware
from apps.api.routes.approvals import router as approvals_router
from apps.api.routes.audit import router as audit_router
from apps.api.routes.auth import router as auth_router
from apps.api.routes.checklists import router as checklists_router
from apps.api.routes.clients import router as clients_router
from apps.api.routes.corrections import router as corrections_router
from apps.api.routes.dashboard import router as dashboard_router
from apps.api.routes.documents import router as documents_router
from apps.api.routes.exceptions import router as exceptions_router
from apps.api.routes.exports import router as exports_router
from apps.api.routes.followups import router as followups_router
from apps.api.routes.integrations import router as integrations_router
from apps.api.routes.members import router as members_router
from apps.api.routes.metrics import router as metrics_router
from apps.api.routes.review import router as review_router
from apps.api.routes.tasks import router as tasks_router
from backend.infrastructure.cache import check_redis, close_redis
from backend.infrastructure.config import Settings, get_settings
from backend.infrastructure.database.engine import check_database, dispose_engine
from backend.infrastructure.logging import configure_logging
from backend.infrastructure.observability import (
    MetricsMiddleware,
    render_metrics,
    setup_metrics,
    setup_tracing,
)

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield
    await dispose_engine()
    await close_redis()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    configure_logging(resolved)
    setup_tracing(resolved)
    setup_metrics(resolved)

    app = FastAPI(
        title="LedgerOps API",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = resolved

    # Added last is outermost: request ids must exist before anything logs or
    # rejects a request.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[resolved.web_origin],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["x-request-id", "x-correlation-id"],
    )
    app.add_middleware(OriginGuardMiddleware, allowed_origins=[resolved.web_origin])
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(RequestContextMiddleware)

    register_error_handlers(app)
    app.include_router(approvals_router)
    app.include_router(auth_router)

    @app.get("/metrics", include_in_schema=False, tags=["ops"])
    async def metrics() -> Response:
        body, content_type = render_metrics()
        return Response(content=body, media_type=content_type)

    app.include_router(clients_router)
    app.include_router(corrections_router)
    app.include_router(documents_router)
    app.include_router(exceptions_router)
    app.include_router(exports_router)
    app.include_router(integrations_router)
    app.include_router(members_router)
    app.include_router(review_router)
    app.include_router(tasks_router)
    app.include_router(checklists_router)
    app.include_router(audit_router)
    app.include_router(dashboard_router)
    app.include_router(followups_router)
    app.include_router(metrics_router)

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

    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app)

    return app


app = create_app()
