"""Storage backends: round-trip, streaming integrity, presigned expiry."""

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from backend.infrastructure.config import get_settings
from backend.infrastructure.storage import (
    LocalFileStorage,
    S3Storage,
    StorageIntegrityError,
    StorageKeyError,
    StorageNotFoundError,
    StorageNotSupportedError,
    build_content_key,
    validate_key,
)
from backend.infrastructure.storage.keys import key_tenant_id

pytestmark = pytest.mark.integration

PAYLOAD = b"ledgerops-storage-roundtrip-\x00\x01\x02" * 64
EXPECTED_SHA256 = hashlib.sha256(PAYLOAD).hexdigest()


async def _chunks(chunks: list[bytes]) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


@pytest.fixture(params=["local", "s3"])
async def backend(request: pytest.FixtureRequest, tmp_path: Path):
    settings = get_settings()
    tenant_id = uuid.uuid4()
    key = build_content_key(tenant_id, EXPECTED_SHA256)
    if request.param == "local":
        storage = LocalFileStorage(tmp_path / "objects")
    else:
        storage = S3Storage(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key.get_secret_value(),
            region=settings.s3_region,
        )
    yield storage, key, tenant_id
    await storage.delete(key)


async def test_put_get_head_delete_roundtrip(backend) -> None:  # type: ignore[no-untyped-def]
    storage, key, tenant_id = backend

    stored = await storage.put_bytes(key, PAYLOAD, content_type="application/pdf")
    assert stored.sha256 == EXPECTED_SHA256
    assert stored.size_bytes == len(PAYLOAD)
    assert key_tenant_id(key) == tenant_id

    assert await storage.exists(key) is True
    head = await storage.head(key)
    assert head.size_bytes == len(PAYLOAD)
    assert head.sha256 == EXPECTED_SHA256

    assert await storage.get_bytes(key) == PAYLOAD
    streamed = b"".join([chunk async for chunk in storage.get_stream(key)])
    assert streamed == PAYLOAD

    await storage.delete(key)
    assert await storage.exists(key) is False
    # Idempotent delete + typed not-found.
    await storage.delete(key)
    with pytest.raises(StorageNotFoundError):
        await storage.head(key)


async def test_streaming_put_verifies_expected_sha256(backend) -> None:  # type: ignore[no-untyped-def]
    storage, key, _tenant_id = backend
    third = len(PAYLOAD) // 3
    parts = [PAYLOAD[:third], PAYLOAD[third : 2 * third], PAYLOAD[2 * third :]]

    stored = await storage.put_stream(key, _chunks(parts), expected_sha256=EXPECTED_SHA256)
    assert stored.sha256 == EXPECTED_SHA256
    assert await storage.get_bytes(key) == PAYLOAD


async def test_streaming_put_rejects_sha256_mismatch_and_stores_nothing(backend) -> None:  # type: ignore[no-untyped-def]
    storage, key, _tenant_id = backend

    with pytest.raises(StorageIntegrityError):
        await storage.put_stream(key, _chunks([PAYLOAD]), expected_sha256="0" * 64)

    assert await storage.exists(key) is False


def test_content_key_format_and_validation() -> None:
    tenant_id = uuid.uuid4()
    key = build_content_key(tenant_id, EXPECTED_SHA256.upper())
    assert key == f"{tenant_id}/{EXPECTED_SHA256[:2]}/{EXPECTED_SHA256}"

    with pytest.raises(StorageKeyError):
        build_content_key(tenant_id, "not-a-digest")

    for unsafe in ("../escape", "/absolute", "a//b", "a\\b", "a/../b", "", "trailing/"):
        with pytest.raises(StorageKeyError):
            validate_key(unsafe)

    assert validate_key(key) == key


async def test_s3_presigned_url_fetches_and_expires() -> None:
    settings = get_settings()
    storage = S3Storage(
        bucket=settings.s3_bucket,
        endpoint_url=settings.s3_endpoint_url,
        access_key_id=settings.s3_access_key_id,
        secret_access_key=settings.s3_secret_access_key.get_secret_value(),
        region=settings.s3_region,
    )
    key = build_content_key(uuid.uuid4(), EXPECTED_SHA256)
    await storage.put_bytes(key, PAYLOAD)
    try:
        url = storage.presign_get(key, expires_seconds=60)
        assert f"/{settings.s3_bucket}/" in url
        # SigV4 carries X-Amz-Expires; RustFS also accepts SigV2 Expires=epoch.
        assert "X-Amz-Expires=60" in url or "Expires=" in url

        async with httpx.AsyncClient(timeout=10) as http:
            fetched = await http.get(url)
            assert fetched.status_code == 200, fetched.text[:200]
            assert fetched.content == PAYLOAD

            expiring = storage.presign_get(key, expires_seconds=1)
            await asyncio.sleep(1.2)
            expired = await http.get(expiring)
            assert expired.status_code in (401, 403)
    finally:
        await storage.delete(key)


def test_local_backend_cannot_presign(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    with pytest.raises(StorageNotSupportedError):
        storage.presign_get("tenant-id/documents/ab/cd", expires_seconds=60)
