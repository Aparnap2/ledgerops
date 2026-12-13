"""Object storage: local filesystem and S3-compatible backends behind one protocol."""

from backend.infrastructure.config import Settings
from backend.infrastructure.storage.base import (
    StorageBackend,
    StorageError,
    StorageIntegrityError,
    StorageKeyError,
    StorageNotFoundError,
    StorageNotSupportedError,
    StorageUnavailableError,
    StoredObject,
)
from backend.infrastructure.storage.keys import build_content_key, validate_key
from backend.infrastructure.storage.local import LocalFileStorage
from backend.infrastructure.storage.s3 import S3Storage

__all__ = [
    "LocalFileStorage",
    "S3Storage",
    "StorageBackend",
    "StorageError",
    "StorageIntegrityError",
    "StorageKeyError",
    "StorageNotFoundError",
    "StorageNotSupportedError",
    "StorageUnavailableError",
    "StoredObject",
    "build_content_key",
    "create_storage",
    "validate_key",
]


def create_storage(settings: Settings) -> StorageBackend:
    """Build the configured backend: ``local`` (default) or ``s3``."""
    mode = settings.storage_backend.strip().lower()
    if mode == "local":
        from pathlib import Path

        return LocalFileStorage(Path(settings.local_storage_root))
    if mode == "s3":
        return S3Storage(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key.get_secret_value(),
            region=settings.s3_region,
        )
    raise StorageError(f"unknown storage backend: {settings.storage_backend!r}")
