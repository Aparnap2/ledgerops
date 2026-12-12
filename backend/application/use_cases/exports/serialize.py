"""Deterministic serialization of an approved snapshot to CSV/JSON bytes.

Pure functions: the same snapshot always produces byte-identical output
(sorted keys/fields, ``\\n`` line endings, fixed float/decimal rendering via
``str``), so ``content_hash`` is a stable fingerprint of the artifact.

Approved snapshot shape (T-4.3, ``approvals.approved_data``)::

    {"extraction_id", "document_version_id", "validation_run_id",
     "ruleset_version", "extraction": <evidenced extracted_data>,
     "corrections_applied": [...], "document": {...}}

JSON choice: ``json.dumps(snapshot, sort_keys=True, indent=2,
ensure_ascii=False)`` plus a single trailing newline (POSIX text-file
convention; the hash covers it consistently), UTF-8 encoded. ``default=str``
only fires for non-JSON-native values a direct caller might hand in
(Decimal/date), never for a snapshot round-tripped through JSONB.

CSV choice: one header ``section,field,value,page,confidence``; scalar
evidenced fields from ``snapshot["extraction"]`` (skipping ``lines``) sorted
by field name, then one row per line field (``lines[i].<key>``, keys sorted,
index order). Money values (``{"amount", "currency"}`` dicts) render as the
amount string; ``None`` renders empty; dates/decimals/strings render raw;
any other mapping/list renders as sorted compact JSON. Cells whose value
starts with ``=``, ``+``, ``-``, ``@``, tab or CR are formula-neutralized
with a leading single quote so spreadsheets cannot execute snapshot text.
"""

import csv
import hashlib
import io
import json
from collections.abc import Mapping
from typing import Any

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CSV_HEADER = ("section", "field", "value", "page", "confidence")


def sha256_hex(data: bytes) -> str:
    """Hex SHA-256 of the final artifact bytes."""
    return hashlib.sha256(data).hexdigest()


def snapshot_to_json(snapshot: dict[str, Any]) -> bytes:
    """Serialize the whole approved snapshot as stable, pretty JSON bytes."""
    text = json.dumps(
        snapshot,
        sort_keys=True,
        indent=2,
        ensure_ascii=False,
        default=str,
    )
    return f"{text}\n".encode()


def _render_value(value: Any) -> str:
    """Render one evidenced/line value as a CSV cell string."""
    if value is None:
        return ""
    if isinstance(value, Mapping):
        amount = value.get("amount")
        if amount is not None:
            return str(amount)
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    if isinstance(value, (list, tuple)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return str(value)


def _neutralize(cell: str) -> str:
    """Prefix spreadsheet-formula-leading cells with a single quote."""
    if cell[:1] in _FORMULA_PREFIXES:
        return f"'{cell}"
    return cell


def _cell(value: Any) -> str:
    """Render then formula-neutralize a value cell."""
    return _neutralize(_render_value(value))


def snapshot_to_csv(snapshot: dict[str, Any]) -> bytes:
    """Serialize ``snapshot["extraction"]`` evidenced fields as CSV bytes."""
    extraction = snapshot.get("extraction")
    if not isinstance(extraction, Mapping):
        extraction = {}

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(_CSV_HEADER)

    for field_name in sorted(str(name) for name in extraction if name != "lines"):
        entry = extraction.get(field_name)
        if isinstance(entry, Mapping) and "value" in entry:
            value: Any = entry.get("value")
            page: Any = entry.get("page")
            confidence: Any = entry.get("confidence")
        else:
            # Plain (unwrapped) value fallback: no evidence metadata.
            value = entry
            page = None
            confidence = None
        writer.writerow(
            [
                "field",
                field_name,
                _cell(value),
                "" if page is None else str(page),
                "" if confidence is None else str(confidence),
            ]
        )

    lines = extraction.get("lines")
    if isinstance(lines, list):
        for index, line in enumerate(lines):
            if not isinstance(line, Mapping):
                writer.writerow(["line", f"lines[{index}]", _cell(line), "", ""])
                continue
            for key in sorted(str(k) for k in line):
                writer.writerow(["line", f"lines[{index}].{key}", _cell(line.get(key)), "", ""])

    return buffer.getvalue().encode("utf-8")
