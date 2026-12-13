"""Storage backend protocol and shared types.

Failures are typed so callers (and metrics/logs) can distinguish storage
problems from queue/processing problems: missing object, invalid key,
integrity mismatch, unsupported operation, unavailable backend.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class StorageError(Exception):
    """Base for all storage failures."""


class StorageNotFoundError(StorageError):
    """The addressed object does not exist."""


class StorageKeyError(StorageError, ValueError):
    """The object key is unsafe or malformed."""


class StorageIntegrityError(StorageError):
    """Streamed content did not match the expected SHA-256."""


class StorageNotSupportedError(StorageError):
    """This backend does not support the requested operation."""


class StorageUnavailableError(StorageError):
    """The backend could not be reached or rejected the operation."""


@dataclass(frozen=True)
class StoredObject:
    key: str
    sha256: str
    size_bytes: int
    content_type: str | None = None


@runtime_checkable
class StorageBackend(Protocol):
    """Async object storage. Implementations must validate keys per-op."""

    async def put_stream(
        self,
        key: str,
        stream: AsyncIterator[bytes],
        *,
        content_type: str | None = None,
        expected_sha256: str | None = None,
    ) -> StoredObject:
        """Consume ``stream``, hash while writing, verify, and store."""
        ...

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
        expected_sha256: str | None = None,
    ) -> StoredObject:
        """Store an in-memory payload (delegates to put_stream)."""
        ...

    def get_stream(self, key: str) -> AsyncIterator[bytes]:
        """Yield the object's bytes in chunks."""
        ...

    async def get_bytes(self, key: str) -> bytes:
        """Read the whole object (small objects / tests)."""
        ...

    async def head(self, key: str) -> StoredObject:
        """Metadata for an existing object; raises StorageNotFoundError."""
        ...

    async def exists(self, key: str) -> bool:
        """True when the object exists."""
        ...

    async def delete(self, key: str) -> None:
        """Delete if present; missing objects are not an error."""
        ...

    async def copy(self, source_key: str, destination_key: str) -> None:
        """Copy an existing object to a new key."""
        ...

    async def move(self, source_key: str, destination_key: str) -> None:
        """Move an object (copy + delete source)."""
        ...

    def presign_get(self, key: str, *, expires_seconds: int = 60) -> str:
        """Short-lived signed GET URL (S3 backend)."""
        ...


async def single_chunk(data: bytes) -> AsyncIterator[bytes]:
    yield data
