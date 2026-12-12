"""Gold dataset model and loader for the evaluation harness (T-2.6).

Dataset file format (see ``evals/README.md``)::

    {"name": "gold-v1", "version": 1, "cases": [
        {"id": "...", "sha256": "<64 lowercase hex>", "filename": "...",
         "mime_type": "application/pdf",
         "expected_document_type": "PURCHASE_INVOICE",
         "expected": {<EvidencedInvoiceExtraction JSON>}}]}

A case is keyed by the SHA-256 of its content (``sha256``, also exposed as
``content_sha256``), which is how the stub fixtures file is keyed. A case
may optionally carry ``content_base64`` (the raw document bytes, base64) so
a real provider can be scored; when present the loader decodes it and
requires its SHA-256 to match ``sha256``. The stub runner looks the
predicted extraction up by that digest (see ``evals/run.py``).

The loader is strict: unknown or missing required keys at the top level or
in any case are rejected, case ids and content digests must be unique, and
each ``expected`` payload must validate as ``EvidencedInvoiceExtraction``
(whose models already forbid extra keys).
"""

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from contracts.extraction.models import DocumentType, EvidencedInvoiceExtraction
from pydantic import ValidationError

__all__ = [
    "CASE_KEYS",
    "TOP_LEVEL_KEYS",
    "DatasetError",
    "GoldCase",
    "GoldDataset",
    "load_dataset",
    "load_dataset_document",
]

_SHA256_RE: re.Pattern[str] = re.compile(r"^[0-9a-f]{64}$")

TOP_LEVEL_KEYS: frozenset[str] = frozenset({"name", "version", "cases"})
"""Keys allowed (and required) at the top level of a dataset file."""

CASE_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "sha256",
        "filename",
        "mime_type",
        "expected_document_type",
        "expected",
        "content_base64",
    }
)
"""Keys allowed for every case in a dataset file (``content_base64`` optional)."""

_REQUIRED_CASE_KEYS: frozenset[str] = CASE_KEYS - {"content_base64"}
"""Keys required for every case in a dataset file."""


class DatasetError(ValueError):
    """Raised when a dataset file does not conform to the expected format."""


@dataclass(frozen=True)
class GoldCase:
    """One gold case: content identity plus the expected extraction."""

    id: str
    sha256: str
    filename: str
    mime_type: str
    expected_document_type: DocumentType
    expected: EvidencedInvoiceExtraction
    content_base64: str | None = None

    @property
    def content_sha256(self) -> str:
        """Content digest used to key stub fixtures (alias of ``sha256``)."""
        return self.sha256

    @property
    def content(self) -> bytes | None:
        """Decoded raw document bytes when ``content_base64`` is present."""
        if self.content_base64 is None:
            return None
        return base64.b64decode(self.content_base64)

    @property
    def content_bytes(self) -> bytes | None:
        """Alias of :attr:`content`."""
        return self.content


@dataclass(frozen=True)
class GoldDataset:
    """A loaded dataset file: metadata plus its cases, in file order."""

    name: str
    version: int
    cases: tuple[GoldCase, ...]


def _require_object(value: object, *, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise DatasetError(f"{context} must be a JSON object")
    return value


def _reject_unknown_or_missing(
    obj: dict[str, Any],
    *,
    allowed: frozenset[str],
    context: str,
    required: frozenset[str] | None = None,
) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise DatasetError(f"{context} has unknown keys: {', '.join(unknown)}")
    missing = sorted((required if required is not None else allowed) - set(obj))
    if missing:
        raise DatasetError(f"{context} is missing required keys: {', '.join(missing)}")


def _require_non_empty_str(value: object, *, context: str) -> str:
    if not isinstance(value, str) or not value:
        raise DatasetError(f"{context} must be a non-empty string")
    return value


def _parse_case(raw: object, *, index: int) -> GoldCase:
    context = f"cases[{index}]"
    obj = _require_object(raw, context=context)
    _reject_unknown_or_missing(
        obj, allowed=CASE_KEYS, context=context, required=_REQUIRED_CASE_KEYS
    )

    case_id = _require_non_empty_str(obj["id"], context=f"{context}.id")
    sha256 = _require_non_empty_str(obj["sha256"], context=f"{context}.sha256")
    if not _SHA256_RE.fullmatch(sha256):
        raise DatasetError(f"case {case_id!r}: sha256 must be 64 lowercase hex characters")
    filename = _require_non_empty_str(obj["filename"], context=f"{context}.filename")
    mime_type = _require_non_empty_str(obj["mime_type"], context=f"{context}.mime_type")

    raw_type = obj["expected_document_type"]
    if not isinstance(raw_type, str):
        raise DatasetError(f"case {case_id!r}: expected_document_type must be a string")
    try:
        expected_type = DocumentType(raw_type)
    except ValueError as exc:
        raise DatasetError(
            f"case {case_id!r}: unknown expected_document_type {raw_type!r}"
        ) from exc

    expected_raw = _require_object(obj["expected"], context=f"case {case_id!r} expected")
    try:
        expected = EvidencedInvoiceExtraction.model_validate(expected_raw)
    except ValidationError as exc:
        raise DatasetError(f"case {case_id!r}: invalid expected extraction: {exc}") from exc

    content_base64: str | None = obj.get("content_base64")
    if content_base64 is not None:
        if not isinstance(content_base64, str):
            raise DatasetError(f"case {case_id!r}: content_base64 must be a string")
        try:
            decoded = base64.b64decode(content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise DatasetError(f"case {case_id!r}: content_base64 is not valid base64") from exc
        if hashlib.sha256(decoded).hexdigest() != sha256:
            raise DatasetError(f"case {case_id!r}: content_base64 sha256 does not match sha256")

    return GoldCase(
        id=case_id,
        sha256=sha256,
        filename=filename,
        mime_type=mime_type,
        expected_document_type=expected_type,
        expected=expected,
        content_base64=content_base64,
    )


def load_dataset_document(path: str | Path) -> GoldDataset:
    """Load and strictly validate a dataset file.

    ``OSError`` (missing/unreadable file) propagates to the caller; malformed
    JSON and every structural violation raise :class:`DatasetError`.
    """
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DatasetError(f"dataset file {path} is not valid JSON: {exc}") from exc

    obj = _require_object(raw, context="dataset")
    _reject_unknown_or_missing(obj, allowed=TOP_LEVEL_KEYS, context="dataset")

    name = _require_non_empty_str(obj["name"], context="dataset.name")
    version_raw = obj["version"]
    if isinstance(version_raw, bool) or not isinstance(version_raw, int) or version_raw < 1:
        raise DatasetError("dataset.version must be a positive integer")

    cases_raw = obj["cases"]
    if not isinstance(cases_raw, list) or not cases_raw:
        raise DatasetError("dataset.cases must be a non-empty array")

    cases = tuple(_parse_case(raw_case, index=i) for i, raw_case in enumerate(cases_raw))

    seen_ids: set[str] = set()
    seen_sha256: set[str] = set()
    for case in cases:
        if case.id in seen_ids:
            raise DatasetError(f"duplicate case id {case.id!r}")
        seen_ids.add(case.id)
        if case.sha256 in seen_sha256:
            raise DatasetError(f"duplicate case sha256 {case.sha256!r} (case {case.id!r})")
        seen_sha256.add(case.sha256)

    return GoldDataset(name=name, version=version_raw, cases=cases)


def load_dataset(path: str | Path) -> list[GoldCase]:
    """Load a dataset file and return its cases (see :func:`load_dataset_document`)."""
    return list(load_dataset_document(path).cases)
