"""Object-storage keys: content-addressed, tenant-scoped, traversal-safe.

Keys are opaque and derived from tenant + content hash, never from a
client-supplied filename:

    {tenant_id}/{sha256[0:2]}/{sha256}

The two-char shard keeps directory listings fan-out bounded on the local
backend. Every backend validates keys on every operation.
"""

import re
import uuid

from backend.infrastructure.storage.base import StorageKeyError

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_KEY_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MAX_KEY_LENGTH = 512


def build_content_key(tenant_id: uuid.UUID, sha256_hex: str) -> str:
    """Build the storage key for a tenant's document content."""
    digest = sha256_hex.strip().lower()
    if not _SHA256_RE.fullmatch(digest):
        raise StorageKeyError(f"invalid sha256 digest: {sha256_hex!r}")
    return f"{tenant_id}/{digest[:2]}/{digest}"


def validate_key(key: str) -> str:
    """Reject unsafe keys: absolute, traversal, empty segments, backslashes."""
    if not key or len(key) > _MAX_KEY_LENGTH:
        raise StorageKeyError("storage key is empty or too long")
    if key.startswith("/") or key.endswith("/") or "\\" in key or "\x00" in key:
        raise StorageKeyError(f"unsafe storage key: {key!r}")
    for segment in key.split("/"):
        if not segment or segment in (".", "..") or not _KEY_SEGMENT_RE.fullmatch(segment):
            raise StorageKeyError(f"unsafe storage key segment: {segment!r}")
    return key


def key_tenant_id(key: str) -> uuid.UUID | None:
    """Tenant UUID encoded in a content key, or None for non-content keys."""
    first = key.split("/", 1)[0]
    try:
        return uuid.UUID(first)
    except ValueError:
        return None
