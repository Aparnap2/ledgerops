"""Local filesystem storage backend (development / single-node pilot).

Writes go to a temp file in the storage root, then atomically rename into
place — a crash never leaves a partial object at the final key. File I/O is
async via ``anyio.Path``; hashing happens in the same pass as writing.
"""

import hashlib
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import anyio
import structlog

from backend.infrastructure.storage.base import (
    StorageIntegrityError,
    StorageNotFoundError,
    StorageNotSupportedError,
    StoredObject,
    single_chunk,
)
from backend.infrastructure.storage.keys import validate_key

logger = structlog.get_logger(__name__)

_CHUNK = 64 * 1024


class LocalFileStorage:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        (self._root / ".tmp").mkdir(exist_ok=True)

    @property
    def root(self) -> Path:
        return self._root

    def _path_for(self, key: str) -> Path:
        validate_key(key)
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root):
            raise StorageNotFoundError(f"storage key escapes root: {key!r}")
        return path

    async def put_stream(
        self,
        key: str,
        stream: AsyncIterator[bytes],
        *,
        content_type: str | None = None,
        expected_sha256: str | None = None,
    ) -> StoredObject:
        destination = self._path_for(key)
        tmp_path = self._root / ".tmp" / f"{uuid.uuid4().hex}.part"
        hasher = hashlib.sha256()
        size = 0
        try:
            async with await anyio.Path(tmp_path).open("wb") as handle:
                async for chunk in stream:
                    if not chunk:
                        continue
                    hasher.update(chunk)
                    size += len(chunk)
                    await handle.write(chunk)
            digest = hasher.hexdigest()
            if expected_sha256 is not None and digest != expected_sha256.lower():
                raise StorageIntegrityError(
                    f"sha256 mismatch for {key}: got {digest}, expected {expected_sha256}"
                )
            destination.parent.mkdir(parents=True, exist_ok=True)
            tmp_path.replace(destination)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        logger.info("storage.put", key=key, sha256=digest, size_bytes=size)
        return StoredObject(key=key, sha256=digest, size_bytes=size, content_type=content_type)

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
        expected_sha256: str | None = None,
    ) -> StoredObject:
        return await self.put_stream(
            key, single_chunk(data), content_type=content_type, expected_sha256=expected_sha256
        )

    async def get_stream(self, key: str) -> AsyncIterator[bytes]:
        path = self._path_for(key)
        if not path.is_file():
            raise StorageNotFoundError(f"object not found: {key}")
        async with await anyio.Path(path).open("rb") as handle:
            while True:
                chunk = await handle.read(_CHUNK)
                if not chunk:
                    break
                yield chunk

    async def get_bytes(self, key: str) -> bytes:
        return b"".join([chunk async for chunk in self.get_stream(key)])

    async def head(self, key: str) -> StoredObject:
        path = self._path_for(key)
        if not path.is_file():
            raise StorageNotFoundError(f"object not found: {key}")
        hasher = hashlib.sha256()
        size = 0
        async for chunk in self.get_stream(key):
            hasher.update(chunk)
            size += len(chunk)
        return StoredObject(key=key, sha256=hasher.hexdigest(), size_bytes=size)

    async def exists(self, key: str) -> bool:
        return self._path_for(key).is_file()

    async def delete(self, key: str) -> None:
        self._path_for(key).unlink(missing_ok=True)
        logger.info("storage.delete", key=key)

    async def copy(self, source_key: str, destination_key: str) -> None:
        destination = self._path_for(destination_key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._root / ".tmp" / f"{uuid.uuid4().hex}.copy"
        async with await anyio.Path(tmp_path).open("wb") as out:
            async for chunk in self.get_stream(source_key):
                await out.write(chunk)
        tmp_path.replace(destination)

    async def move(self, source_key: str, destination_key: str) -> None:
        source = self._path_for(source_key)
        destination = self._path_for(destination_key)
        if not source.is_file():
            raise StorageNotFoundError(f"object not found: {source_key}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.replace(destination)

    def presign_get(self, key: str, *, expires_seconds: int = 60) -> str:
        validate_key(key)
        raise StorageNotSupportedError(
            "local filesystem backend cannot presign URLs; stream via get_stream()"
        )
