"""LedgerOps API entrypoint."""

from fastapi import FastAPI

app = FastAPI(
    title="LedgerOps API",
    version="0.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)


@app.get("/health", tags=["ops"])
async def health() -> dict[str, str]:
    """Liveness probe. Dependency checks arrive in T-0.2."""
    return {"status": "ok"}
