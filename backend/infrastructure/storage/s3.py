"""S3-compatible storage backend (RustFS/MinIO/AWS) via boto3.

boto3 is synchronous; every call runs in a thread. Uploads spool to a temp
file while hashing (so the SHA-256 is verified before the object becomes
visible), then use boto3's managed multipart upload. Downloads likewise
spool to a temp file and stream from disk. Path-style addressing is forced,
which RustFS/MinIO require behind localhost endpoints.
"""

import asyncio
import hashlib
import tempfile
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio
import boto3
import structlog
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from backend.infrastructure.storage.base import (
    StorageIntegrityError,
    StorageNotFoundError,
    StorageNotSupportedError,
    StorageUnavailableError,
    StoredObject,
    single_chunk,
)
from backend.infrastructure.storage.keys import validate_key

logger = structlog.get_logger(__name__)

_CHUNK = 64 * 1024


class S3Storage:
    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None,
        access_key_id: str,
        secret_access_key: str,
        region: str = "us-east-1",
        client: Any | None = None,
    ) -> None:
        self._bucket = bucket
        self._client = client or boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            region_name=region,
            config=BotoConfig(s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
        )
        self._bucket_checked = client is not None

    @property
    def bucket(self) -> str:
        return self._bucket

    def _ensure_bucket_sync(self) -> None:
        if self._bucket_checked:
            return
        try:
            self._client.head_bucket(Bucket=self._bucket)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code not in ("404", "NoSuchBucket"):
                raise StorageUnavailableError(f"head_bucket failed: {exc}") from exc
            try:
                self._client.create_bucket(Bucket=self._bucket)
            except (BotoCoreError, ClientError) as create_exc:
                raise StorageUnavailableError(f"create_bucket failed: {create_exc}") from create_exc
        except BotoCoreError as exc:
            raise StorageUnavailableError(f"head_bucket failed: {exc}") from exc
        self._bucket_checked = True

    async def _run(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        await asyncio.to_thread(self._ensure_bucket_sync)
        return await asyncio.to_thread(fn, *args, **kwargs)

    async def put_stream(
        self,
        key: str,
        stream: AsyncIterator[bytes],
        *,
        content_type: str | None = None,
        expected_sha256: str | None = None,
    ) -> StoredObject:
        validate_key(key)
        hasher = hashlib.sha256()
        size = 0
        tmp_path = Path(tempfile.gettempdir()) / f"ledgerops-{uuid.uuid4().hex}.part"
        try:
            with tmp_path.open("wb") as tmp:
                async for chunk in stream:
                    if not chunk:
                        continue
                    hasher.update(chunk)
                    size += len(chunk)
                    tmp.write(chunk)
            digest = hasher.hexdigest()
            if expected_sha256 is not None and digest != expected_sha256.lower():
                raise StorageIntegrityError(
                    f"sha256 mismatch for {key}: got {digest}, expected {expected_sha256}"
                )
            extra: dict[str, Any] = {"Metadata": {"sha256": digest}}
            if content_type:
                extra["ContentType"] = content_type

            def _upload() -> None:
                with tmp_path.open("rb") as handle:
                    self._client.upload_fileobj(handle, self._bucket, key, ExtraArgs=extra)

            try:
                await self._run(_upload)
            except StorageUnavailableError:
                raise
            except (BotoCoreError, ClientError) as exc:
                raise StorageUnavailableError(f"upload failed for {key}: {exc}") from exc
        finally:
            tmp_path.unlink(missing_ok=True)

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
        validate_key(key)
        tmp_path = Path(tempfile.gettempdir()) / f"ledgerops-{uuid.uuid4().hex}.part"
        tmp_path.touch()

        def _download() -> None:
            try:
                with tmp_path.open("wb") as out:
                    self._client.download_fileobj(self._bucket, key, out)
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code in ("404", "NoSuchKey"):
                    raise StorageNotFoundError(f"object not found: {key}") from exc
                raise StorageUnavailableError(f"download failed for {key}: {exc}") from exc
            except BotoCoreError as exc:
                raise StorageUnavailableError(f"download failed for {key}: {exc}") from exc

        try:
            await self._run(_download)
            async with await anyio.Path(tmp_path).open("rb") as handle:
                while True:
                    chunk = await handle.read(_CHUNK)
                    if not chunk:
                        break
                    yield chunk
        finally:
            tmp_path.unlink(missing_ok=True)

    async def get_bytes(self, key: str) -> bytes:
        return b"".join([chunk async for chunk in self.get_stream(key)])

    async def head(self, key: str) -> StoredObject:
        validate_key(key)
        try:
            meta = await self._run(self._client.head_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("404", "NoSuchKey", "NotFound"):
                raise StorageNotFoundError(f"object not found: {key}") from exc
            raise StorageUnavailableError(f"head failed for {key}: {exc}") from exc
        except BotoCoreError as exc:
            raise StorageUnavailableError(f"head failed for {key}: {exc}") from exc
        metadata = meta.get("Metadata") or {}
        return StoredObject(
            key=key,
            sha256=str(metadata.get("sha256", "")),
            size_bytes=int(meta.get("ContentLength", 0)),
            content_type=meta.get("ContentType"),
        )

    async def exists(self, key: str) -> bool:
        try:
            await self.head(key)
            return True
        except StorageNotFoundError:
            return False

    async def delete(self, key: str) -> None:
        validate_key(key)
        try:
            await self._run(self._client.delete_object, Bucket=self._bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailableError(f"delete failed for {key}: {exc}") from exc
        logger.info("storage.delete", key=key)

    async def copy(self, source_key: str, destination_key: str) -> None:
        validate_key(source_key)
        validate_key(destination_key)
        try:
            await self._run(
                self._client.copy_object,
                Bucket=self._bucket,
                Key=destination_key,
                CopySource={"Bucket": self._bucket, "Key": source_key},
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageUnavailableError(
                f"copy failed {source_key} -> {destination_key}: {exc}"
            ) from exc

    async def move(self, source_key: str, destination_key: str) -> None:
        await self.copy(source_key, destination_key)
        await self.delete(source_key)

    def presign_get(self, key: str, *, expires_seconds: int = 60) -> str:
        validate_key(key)
        if not 1 <= expires_seconds <= 3600:
            raise StorageNotSupportedError("expires_seconds must be between 1 and 3600")
        url: str = self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": key},
            ExpiresIn=expires_seconds,
        )
        return url
