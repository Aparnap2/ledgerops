"""Malware scanning hook for document intake.

The M1 foundation ships a no-op scanner behind this interface. A real
engine (ClamAV etc.) plugs in here later without touching the upload path:
``clean`` proceeds, anything else quarantines (the staged object is deleted
and no document row is created).
"""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ScanResult:
    status: str  # "clean" | "infected" | "error"
    detail: str | None = None


@runtime_checkable
class MalwareScanner(Protocol):
    async def scan(self, storage_key: str, sha256: str) -> ScanResult:
        """Scan the staged object. Must never raise for a positive detection."""
        ...


class NoOpMalwareScanner:
    """Foundation scanner: accepts everything, logs that no scanning ran."""

    async def scan(self, storage_key: str, sha256: str) -> ScanResult:
        logger.warning("malware_scan.noop", storage_key=storage_key, sha256=sha256)
        return ScanResult(status="clean", detail="no-op scanner (not configured)")
