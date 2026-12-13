"""Redis connection used for readiness checks and later queue access."""

from redis.asyncio import Redis

from backend.infrastructure.config import get_settings

_client: Redis | None = None


def get_redis() -> Redis:
    global _client
    if _client is None:
        _client = Redis.from_url(get_settings().redis_url)
    return _client


async def check_redis() -> None:
    # Ephemeral client per probe: the shared client is bound to the event
    # loop that created it, which breaks probes under TestClient/anyio loops
    # (and after loop restarts). Readiness checks are infrequent.
    client = Redis.from_url(get_settings().redis_url)
    try:
        await client.ping()
    finally:
        await client.aclose()


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
